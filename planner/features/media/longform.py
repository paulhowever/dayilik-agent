"""A long record (voice, audio, video, up to 20 MB and 60 min) in the chat with the bot -> a transcript.

The handler only checks the limits, answers «расшифровываю…» and starts a background job, so the update handler
returns at once. The job waits its turn in the whisper queue (one record at a time, nice 19, one thread), edits the
progress line in place, sends a .txt with [mm:ss] marks back and turns the progress line into a short summary made
by ONE model call: key points, decisions, tasks with dates. No speaker labels in v1. Tasks are only listed:
the chat with the bot is never the plan.
"""

from __future__ import annotations

import asyncio
import logging
from html import escape
from typing import TYPE_CHECKING, Any, cast

from planner.features.media.files import FileRef, reply
from planner.features.media.transcribe import (
    Cancelled,
    LongTranscriber,
    RecordProgress,
    Segment,
    TooLong,
    Transcriber,
    TranscriberUnavailable,
    get_transcriber,
    media_state,
    queue,
)
from planner.llm.base import LLMError

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage

log = logging.getLogger(__name__)

LONG_LIMIT = 60 * 60  # seconds
CHAT_VOICE_LIMIT = 3 * 60  # a voice message in the chat up to this long is a question, a longer one a record
PROGRESS_EVERY = 60.0  # seconds between edits of the progress line
SUMMARY_TASK = "transcript_summary"
SUMMARY_INPUT_LIMIT = 60_000  # characters of the transcript the model sees (an hour of speech is ≈50 000)
SHUTDOWN_GRACE = 5.0

TOO_BIG = ("Файл больше 20 МБ: Telegram не даёт боту его скачать. Разрежь запись на части до 20 МБ (или сожми) "
           "и пришли по очереди.")
TOO_LONG = "Запись длиннее 60 минут — столько не расшифровываю. Разрежь её на части до часа."
WHISPER_MISSING = ("Расшифровка идёт на сервере через faster-whisper, а он не установлен: <code>VOICE=1</code> в .env "
                   "и <code>docker compose up -d --build</code>.")
LOAD_FAILED = "Не смог загрузить модель расшифровки, попробуй позже."
DOWNLOAD_FAILED = "Не смог скачать запись из Telegram, пришли ещё раз."
FAILED = "Не смог расшифровать запись."
NO_SPEECH = "Не разобрал речь в записи."
INTERRUPTED = "⏹ Расшифровку прервал перезапуск бота — пришли запись ещё раз."
QUEUED = "🎙 В очереди на расшифровку…"
STARTED = "🎙 Расшифровываю…"

SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "points": {"type": "array", "items": {"type": "string"}},
        "decisions": {"type": "array", "items": {"type": "string"}},
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "due": {"type": ["string", "null"]}},
                "required": ["title", "due"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["points", "decisions", "tasks"],
    "additionalProperties": False,
}
SUMMARY_SYSTEM = (
    "Тебе дают расшифровку записи (голосовое, созвон, лекция) с метками времени [мм:сс]. Расшифровка "
    "автоматическая, в ней бывают ошибки распознавания. Кто говорит, не размечено — не угадывай. "
    "Верни по-русски: points — 3–7 главных мыслей, decisions — принятые решения (пусто, если их нет), "
    "tasks — задачи и договорённости: title коротко, due — срок словами из записи (например «до пятницы», "
    "«15 ноября») или null. Каждый пункт одной короткой фразой, только то, что есть в записи, без markdown."
)
LIST_LIMITS = {"points": 7, "decisions": 5, "tasks": 10}
ITEM_CHARS = 200
MESSAGE_CHARS = 3900  # Telegram's limit is 4096


def wants(file: FileRef) -> bool:
    """In the chat with the bot: audio, video and voice messages longer than a question are records."""
    if file.kind in ("voice", "video_note"):
        return (file.duration or 0) > CHAT_VOICE_LIMIT
    return file.is_recording


def mmss(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 60:02d}:{total % 60:02d}"


def render_text(segments: list[Segment]) -> str:
    return "\n".join(f"[{mmss(s.start)}] {s.text}" for s in segments)


def _jobs(ctx: AppContext) -> set[asyncio.Task[None]]:
    return media_state(ctx).setdefault("jobs", set())


async def start(ctx: AppContext, msg: IncomingMessage, file: FileRef, transcriber: Transcriber | None = None) -> None:
    """Check the limits and start the background job; returns as soon as «расшифровываю…» is sent."""
    if file.too_big:
        await reply(ctx, msg, TOO_BIG)
        return
    if (file.duration or 0) > LONG_LIMIT:
        await reply(ctx, msg, TOO_LONG)
        return
    try:
        engine = await get_transcriber(ctx, transcriber)
    except TranscriberUnavailable:
        await reply(ctx, msg, WHISPER_MISSING)
        return
    except Exception as exc:  # noqa: BLE001 - the model could not be downloaded or loaded
        log.warning("whisper model load failed: %s", type(exc).__name__)
        await reply(ctx, msg, LOAD_FAILED)
        return
    if not hasattr(engine, "segments"):
        log.warning("transcriber %s has no segments()", type(engine).__name__)
        await reply(ctx, msg, FAILED)
        return
    queued = queue(ctx).locked()
    status_id = await reply(ctx, msg, QUEUED if queued else STARTED)
    task = asyncio.create_task(_job(ctx, msg, file, cast(LongTranscriber, engine), status_id, queued=queued))
    jobs = _jobs(ctx)
    jobs.add(task)
    task.add_done_callback(jobs.discard)


async def cancel_jobs(ctx: AppContext) -> None:
    """Shutdown: stop the jobs (the whisper thread stops at the next segment) and tell the owner."""
    jobs = list(_jobs(ctx))
    for task in jobs:
        task.cancel()
    if jobs:
        await asyncio.wait(jobs, timeout=SHUTDOWN_GRACE)


async def _status(ctx: AppContext, msg: IncomingMessage, status_id: int, text: str) -> None:
    try:
        await ctx.tg.edit(status_id, text, chat_id=msg.chat_id)
    except Exception as exc:  # noqa: BLE001 - a deleted progress line must not stop the job
        log.info("transcript progress edit failed: %s", type(exc).__name__)


async def _job(ctx: AppContext, msg: IncomingMessage, file: FileRef, engine: LongTranscriber, status_id: int, *,
               queued: bool) -> None:
    progress = RecordProgress(limit=LONG_LIMIT, total=float(file.duration) if file.duration else None)
    try:
        await _transcribe(ctx, msg, file, engine, status_id, progress, queued=queued)
    except asyncio.CancelledError:
        progress.cancel.set()
        await _status(ctx, msg, status_id, INTERRUPTED)
        raise
    except Exception:
        log.exception("transcript job failed")
        await _status(ctx, msg, status_id, FAILED)


async def _transcribe(ctx: AppContext, msg: IncomingMessage, file: FileRef, engine: LongTranscriber,
                      status_id: int, progress: RecordProgress, *, queued: bool) -> None:
    async with queue(ctx):
        if queued:
            await _status(ctx, msg, status_id, STARTED)
        try:
            data = await ctx.tg.download(file.file_id)
        except Exception as exc:  # noqa: BLE001 - any Telegram/network failure ends with a short notice
            log.warning("record download failed: %s", type(exc).__name__)
            await _status(ctx, msg, status_id, DOWNLOAD_FAILED)
            return
        work = asyncio.ensure_future(engine.segments(data, kind=file.kind, progress=progress))
        del data  # the whisper thread holds its own reference while it decodes
        try:
            while not (await asyncio.wait({work}, timeout=PROGRESS_EVERY))[0]:
                if progress.total:
                    await _status(ctx, msg, status_id, f"{STARTED} {mmss(progress.done)} из {mmss(progress.total)}")
            segments = work.result()
        except TooLong:
            await _status(ctx, msg, status_id, TOO_LONG)
            return
        except Cancelled:
            await _status(ctx, msg, status_id, INTERRUPTED)
            return
        except asyncio.CancelledError:
            progress.cancel.set()  # the whisper thread stops at its next segment
            work.cancel()
            raise
        except Exception as exc:  # noqa: BLE001 - a broken or unsupported file
            log.warning("long transcription failed: %s", type(exc).__name__)
            await _status(ctx, msg, status_id, FAILED)
            return
    if not segments:
        await _status(ctx, msg, status_id, NO_SPEECH)
        return
    length = mmss(progress.total or segments[-1].end)
    when = ctx.clock.local(msg.date)
    header = (f"Расшифровка записи от {when:%d.%m.%Y %H:%M}, длина {length}.\n"
              "Распознано автоматически на сервере (faster-whisper), возможны ошибки; кто говорит, не размечено.\n\n")
    body = render_text(segments)
    await ctx.tg.send_document((header + body + "\n").encode(), f"transcript-{when:%Y-%m-%d-%H%M}.txt",
                               caption=f"🎙 Расшифровка, {length}", thread_id=msg.thread_id, reply_to=msg.msg_id,
                               chat_id=msg.chat_id)
    await _status(ctx, msg, status_id, f"✍️ Расшифровал {length}, делаю выжимку…")
    await _status(ctx, msg, status_id, await summary_text(ctx, body, length, caption=msg.text.strip()))


async def summary_text(ctx: AppContext, transcript: str, length: str, *, caption: str = "") -> str:
    """The progress line's final text: the summary from one model call, or a note when it failed."""
    head = f"🎙 <b>Запись {length}</b> — полный текст в файле."
    clipped = transcript if len(transcript) <= SUMMARY_INPUT_LIMIT else transcript[:SUMMARY_INPUT_LIMIT] + "\n[…]"
    content = f"Подпись к записи: {caption}\n\n{clipped}" if caption else clipped
    try:
        data = await ctx.llm.complete(SUMMARY_TASK, SUMMARY_SCHEMA, "text", system=SUMMARY_SYSTEM, content=content,
                                      max_tokens=1500)
    except LLMError as exc:
        log.warning("transcript summary skipped: %s", type(exc).__name__)
        return f"{head}\nВыжимку сделать не вышло: GigaChat недоступен."
    lines = [head]
    for key, title in (("points", "Главное"), ("decisions", "Решения"), ("tasks", "Задачи")):
        entries = [_entry(key, e) for e in (data.get(key) or [])[:LIST_LIMITS[key]]] if isinstance(data, dict) else []
        entries = [e for e in entries if e]
        if entries:
            lines += ["", f"<b>{title}</b>", *(f"• {escape(e)}" for e in entries)]
    if len(lines) == 1:
        lines.append("Выжимка пустая: в записи не нашлось главного.")
    text = "\n".join(lines)
    return text if len(text) <= MESSAGE_CHARS else text[:MESSAGE_CHARS].rsplit("\n", 1)[0] + "\n…"


def _entry(key: str, raw: Any) -> str:
    if key == "tasks":
        if not isinstance(raw, dict) or not isinstance(raw.get("title"), str):
            return ""
        due = raw.get("due")
        text = f"{raw['title'].strip()} — {due.strip()}" if isinstance(due, str) and due.strip() else raw["title"]
    else:
        text = raw if isinstance(raw, str) else ""
    text = " ".join(text.split())
    return text if len(text) <= ITEM_CHARS else text[: ITEM_CHARS - 1] + "…"
