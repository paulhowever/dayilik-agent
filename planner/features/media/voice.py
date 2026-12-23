"""Voice messages and video notes: local transcription, then the same path as typed text.

In a plan topic the transcript goes to the intake like a typed message; in the chat with the bot («бот», private)
it is a question for the chat, never plan lines. Records longer than VOICE_LIMIT are refused before the download:
on a single shared CPU ten minutes of speech already take a few minutes to decode.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from html import escape
from typing import TYPE_CHECKING

from planner.features.media.files import TOO_BIG, FileRef, reply
from planner.features.media.transcribe import Transcriber, TranscriberUnavailable, get_transcriber, media_state, queue
from planner.services.chat import chat_text
from planner.services.dispatch import dispatch_text
from planner.topics import CHAT_ROLES
from planner.text.ru import clip

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage

log = logging.getLogger(__name__)

WHISPER_MISSING = (
    "Голосовые и кружки расшифровываются на сервере через faster-whisper, а он не установлен. "
    "В Docker: <code>VOICE=1</code> в .env и <code>docker compose up -d --build</code>; "
    "без Docker: <code>uv sync --extra voice</code> и перезапусти бота."
)
NOT_HEARD = "🙈"  # every voice message without whisper gets it, the notice above only once a day
DOWNLOAD_FAILED = "Не смог скачать файл из Telegram, попробуй ещё раз."
TRANSCRIBE_FAILED = "Не смог расшифровать сообщение."
NO_SPEECH = "Не разобрал речь в сообщении."
VOICE_LIMIT = 10 * 60  # seconds
TOO_LONG = ("Запись длиннее 10 минут — в план такие не разбираю. Кинь её в «бот»: пришлю расшифровку файлом "
            "и выжимку.")


async def handle_voice(ctx: AppContext, msg: IncomingMessage, file: FileRef,
                       transcriber: Transcriber | None = None) -> None:
    """Download, transcribe locally and dispatch the transcript (so replies to prompts work by voice too)."""
    if file.too_big:
        await reply(ctx, msg, TOO_BIG)
        return
    if (file.duration or 0) > VOICE_LIMIT:
        await reply(ctx, msg, TOO_LONG)
        return
    try:
        engine = await get_transcriber(ctx, transcriber)
    except TranscriberUnavailable:
        state = media_state(ctx)
        today = ctx.clock.today()
        if state.get("whisper_notice_day") != today:
            state["whisper_notice_day"] = today
            await reply(ctx, msg, WHISPER_MISSING)
        await ctx.tg.react(msg.msg_id, NOT_HEARD, chat_id=msg.chat_id)
        return
    except Exception as exc:  # noqa: BLE001 - e.g. the model could not be downloaded or loaded
        log.warning("whisper model load failed: %s", type(exc).__name__)
        await reply(ctx, msg, TRANSCRIBE_FAILED)
        return
    try:
        data = await ctx.tg.download(file.file_id)
    except Exception as exc:  # noqa: BLE001 - any Telegram/network failure ends with a short notice
        log.warning("voice download failed: %s", type(exc).__name__)
        await reply(ctx, msg, DOWNLOAD_FAILED)
        return
    try:
        async with queue(ctx):
            transcript = (await engine.transcribe(data, kind=file.kind)).strip()
    except Exception as exc:  # noqa: BLE001 - decoder errors must not kill the handler
        log.warning("transcription failed: %s", type(exc).__name__)
        await reply(ctx, msg, TRANSCRIBE_FAILED)
        return
    if not transcript:
        await reply(ctx, msg, NO_SPEECH)
        return

    caption = msg.text.strip()
    text = f"{caption}\n{transcript}" if caption else transcript
    incoming = replace(msg, text=text, transcript=transcript, struck=[])
    if msg.topic in CHAT_ROLES:  # the chat with the bot: answered like a typed question
        await chat_text(ctx, incoming)
        return
    await dispatch_text(ctx, incoming)
    await _report_if_empty(ctx, incoming, transcript)


async def _report_if_empty(ctx: AppContext, msg: IncomingMessage, transcript: str) -> None:
    """Parsed but nothing came out: show what was heard, otherwise a voice message vanishes silently."""
    if not await ctx.messages.segments(msg.chat_id, msg.msg_id):
        return  # answered a prompt or consumed before parsing (glossary, another feature)
    if await ctx.items.by_source(msg.chat_id, msg.msg_id):
        return
    await reply(ctx, msg, f"🎙 «{escape(clip(transcript, 300))}»\nДел не нашёл.")
