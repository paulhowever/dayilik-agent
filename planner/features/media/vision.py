"""Photos, screenshots and PDFs: Claude reads the file directly; the caption outranks the content.

The answer gives the document type, a summary, actionable items (cards) and, optionally, the open item
the file closes (Report.pdf -> «сдать отчёт»), which the user confirms with a button.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from datetime import date
from html import escape, unescape
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardButton

from planner.features.media.files import (
    IMAGE_LIMIT,
    PDF,
    TELEGRAM_LIMIT,
    VISION_IMAGE_TYPES,
    FileRef,
    caption_fallback,
    chat_caption,
    reply,
    sniff_media_type,
)
from planner.features.media import gate, study_files
from planner.features.media.transcribe import media_state
from planner.llm.base import BudgetExceeded, LLMError, ProviderUnavailable
from planner.models import IncomingMessage, Item, ItemStatus, ItemType, stage_label
from planner.services import capture, capture_edits, ceilings, chat_actions, subjects
from planner.services.parse import PARSE_SCHEMA
from planner.text import deadlines
from planner.text.dates import calendar_block, fmt_when, message_stamp, week_monday
from planner.text.glossary import glossary_prompt
from planner.text.redact import redact
from planner.text.segment import Segment, normalize
from planner.text.subjects import canonical, named_in
from planner.text.ru import clip

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.repo.small import PendingInput
    from planner.services.chat_actions.base import Proposed
    from planner.services.parse import Draft

log = logging.getLogger(__name__)

TASK = "media_file"
MAX_OPEN_ITEMS = 80
MAX_ITEMS = 30  # a week of classes on one timetable is over 15
MAX_ALBUM_FILES = 3  # files of one album that go to the model together
DOWNLOAD_SECONDS = 90  # of one file, getFile too: one that hangs does not keep its place in the gate
GATE = gate.Gate()  # the process's, as its memory is

_parse_item = PARSE_SCHEMA["properties"]["items"]["items"]
_ITEM_PROPS: dict[str, Any] = {k: v for k, v in _parse_item["properties"].items() if k != "segment"}
_ITEM_PROPS["source"] = {"type": "string"}
_ITEM_PROPS["url"] = {"anyOf": [{"type": "string"}, {"type": "null"}]}

FILE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "doc_type": {"type": "string"},
        "summary": {"type": "string"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": _ITEM_PROPS,
                "required": list(_ITEM_PROPS),
                "additionalProperties": False,
            },
        },
        "closes_item_id": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        "study": study_files.STUDY_SCHEMA,
    },
    "required": ["doc_type", "summary", "items", "closes_item_id", "study"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """Ты разбираешь файл (фото, скриншот или PDF), который пользователь прислал в свой личный \
планер в Telegram. Подпись к файлу важнее содержимого: если подпись говорит, что сделать или что это за файл, \
следуй ей, а содержимое используй как контекст.

Верни:
- doc_type: тип файла коротко по-русски (справка, скан задания, скриншот переписки, расписание, билет, чек, фото…);
- summary: одно-два предложения о том, что в файле; без номеров карт, счетов, документов и кодов;
- items: дела, которые следуют из подписи и файла (сроки, встречи, задачи). Не придумывай дел: если файл \
просто информация, верни пустой список. Не дублируй открытые пункты из списка;
- closes_item_id: id открытого пункта из списка «Открытые пункты», который этот файл закрывает (например, \
скан справки закрывает «справку залить», фото выполненной лабы закрывает «лаба залить»), иначе null. \
Выбирай только id из списка и только при явном совпадении.
""" + study_files.PROMPT + """

Поля пункта:
- type: event (встреча или занятие в конкретный день или время), deadline (срок сдачи), task (дело), note (заметка);
- title: короткое название в стиле пользователя, без даты и времени;
- date, end_date: YYYY-MM-DD или null; start_time, end_time: HH:MM или null;
- topic_guess: одна из ролей summary, itmo, gym, work, it, fam, me или роль текущего топика;
- subject: полное название учебного предмета (для учёбы), иначе null;
- stage: для учебных задач do (сделать), defend (защитить), upload (залить), иначе null;
- confidence: от 0 до 1;
- source: короткая цитата из подписи или файла, из которой взят пункт;
- url: ссылка на задание из подписи или файла, если она есть, иначе null.

Учебное задание с карточки (дз, лаба, проект): title — название задания с карточки (с этапом), без предмета \
и без слов о дедлайне; предмет — в subject. Мягкий (soft) и жёсткий (hard) дедлайн — два пункта с одним title.

Если файлов несколько, это один альбом с одной подписью: разбери их вместе и не дублируй дела.

Даты: относительные считай от даты сообщения, дата без года — ближайшая будущая, день недели бери только \
из таблицы «Календарь»."""

FAILED = "Не смог разобрать файл: сервис недоступен. Попробуй позже."
UNREADABLE = "Не смог прочитать файл."
BUDGET = "Дневной лимит вызовов LLM исчерпан: файл не разобран, подпись разберу как текст."
DOWNLOAD_FAILED = "Не смог скачать файл из Telegram, попробуй ещё раз."
BUSY = "Сейчас читаю много файлов, до этого очередь не дошла: пришли его ещё раз через пару минут."
UNSUPPORTED = "Этот формат не читаю (GIF, WebP и прочие): пришли фото, PNG, JPEG или PDF."
WIDE = "широкий скрин: лучше пришли как файл (без сжатия)"
IMAGE_TOO_BIG = "Картинка больше 5 МБ: пришли её как фото (Telegram сожмёт) или в PDF."
# a guest's ceilings: files a day, the chat's and the Mini App's together; his PDF
# up to 5 MB, as a picture (a big PDF is his most expensive call)
FILES_DONE = "На сегодня файлов хватит: дневной лимит. Завтра пришли ещё."
FILES_QUIET = ""  # a file past the ceiling after the line: no answer in the chat, «files» on the Mini App's screen
PDF_TOO_BIG = "PDF больше 5 МБ: сохрани нужные страницы отдельно."
# the Mini App's word for each notice (webapp/upload): the screen says it in its own words
WORDS = {FAILED: "failed", UNREADABLE: "unreadable", BUDGET: "budget", BUSY: "busy", UNSUPPORTED: "type",
         IMAGE_TOO_BIG: "too_big", FILES_DONE: "files", FILES_QUIET: "files",
         PDF_TOO_BIG: "pdf_guest"}


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def file_block(data: bytes, media_type: str) -> dict[str, Any]:
    kind = "document" if media_type == PDF else "image"
    encoded = base64.b64encode(data).decode("ascii")
    return {"type": kind, "source": {"type": "base64", "media_type": media_type, "data": encoded}}


async def open_items_for(ctx: AppContext, msg: IncomingMessage) -> list[Item]:
    """Open items offered as close candidates: the message's topic first, newest first."""
    items = await ctx.items.open_items()
    items.sort(key=lambda i: (i.topic != msg.topic, -(i.id or 0)))
    return items[:MAX_OPEN_ITEMS]


def _file_label(file: FileRef) -> str:
    return file.name or ("фото" if file.kind == "photo" else "документ")


def _item_line(item: Item, today: date) -> str:
    extra = [item.topic or "без топика"]
    if item.stage:
        extra.append(f"стадия: {stage_label(item.stage)}")
    if item.start_at is not None:
        extra.append(fmt_when(item.start_at, item.end_at, item.all_day, today))
    return f"{item.id}: {item.title} [{', '.join(extra)}]"


async def build_prompt_text(ctx: AppContext, msg: IncomingMessage, files: list[FileRef],
                            open_items: list[Item]) -> str:
    """The text block next to the file. Redacted here as well, before it ever reaches the LLM layer."""
    local = ctx.clock.local(msg.date)
    caption = msg.text.strip()
    lines = [
        "Подпись к файлу (важнее содержимого файла):",
        caption or "(подписи нет)",
        "",
        f"Файл: {_file_label(files[0])}" if len(files) == 1 else
        f"Файлов: {len(files)} (один альбом, разбери их вместе): " + ", ".join(_file_label(f) for f in files),
        message_stamp(local),
        f"Топик: {msg.topic or 'general'}",
    ]
    if msg.forward_from:
        lines.append(f"Переслано от: {msg.forward_from}")
    week_start = week_monday(local.date())
    glossary = glossary_prompt(await subjects.glossary(ctx))  # a groupmate's: the group's abbreviations too
    lines += ["", *calendar_block(week_start), "", "Словарь сокращений:", glossary or "(пусто)",
              "", "Открытые пункты (id: название):"]
    today = ctx.clock.today()
    lines += [_item_line(i, today) for i in open_items] or ["(нет)"]
    lines += await study_files.prompt_lines(ctx)
    return redact("\n".join(lines))


def _segments_for(raw_items: list[Any], msg: IncomingMessage) -> tuple[list[dict[str, Any]], list[Segment]]:
    """Synthetic segments (one per returned item) so the core converter validates dates and fields."""
    raws: list[dict[str, Any]] = []
    segments: list[Segment] = []
    for raw in raw_items[:MAX_ITEMS]:
        if not isinstance(raw, dict):
            continue
        idx = len(segments)
        source = str(raw.get("source") or raw.get("title") or "").strip()[:200] or "файл"
        digest = hashlib.sha1(f"{msg.kind}|{idx}|{normalize(source)}".encode()).hexdigest()[:16]
        segments.append(Segment(idx=idx, text=source, hash=f"m{digest}"))
        raws.append({**raw, "segment": idx})
    return raws, segments


async def _fetch(ctx: AppContext, file: FileRef) -> tuple[dict[str, Any], str] | str:
    """(the model's block, media type) of one file, or the notice that says why it cannot be read. The raw bytes live
    only here: while the model thinks there is its base64 alone."""
    try:
        async with asyncio.timeout(DOWNLOAD_SECONDS):
            data = await ctx.tg.download(file.file_id)
    except Exception as exc:  # noqa: BLE001 - any Telegram/network failure ends with a short notice
        log.warning("file download failed: %s", type(exc).__name__)
        return DOWNLOAD_FAILED
    return checked(data, file.mime if file.mime in VISION_IMAGE_TYPES or file.mime == PDF else None,
                   pdf_limit=pdf_limit(ctx))


def pdf_limit(ctx: AppContext) -> int:
    """The biggest PDF read for him: the owner's as Telegram allows, a guest's as a picture."""
    return TELEGRAM_LIMIT if ctx.runs_instance else IMAGE_LIMIT


def checked(data: bytes, declared: str | None, *, pdf_limit: int = TELEGRAM_LIMIT) -> tuple[dict[str, Any], str] | str:
    """(the model's block, media type) of a file's bytes, or the notice why they are not read: the first bytes say
    the type, the declared one only fills in where they say nothing."""
    media_type = sniff_media_type(data) or declared
    if media_type not in VISION_IMAGE_TYPES and media_type != PDF:
        return UNSUPPORTED
    if media_type != PDF and len(data) > IMAGE_LIMIT:
        return IMAGE_TOO_BIG
    if media_type == PDF and len(data) > pdf_limit:
        return PDF_TOO_BIG
    return file_block(data, media_type), media_type


def _weight(file: FileRef) -> int:
    """Its size, or the most such a file weighs when Telegram did not say."""
    return file.size or (TELEGRAM_LIMIT if file.is_pdf else IMAGE_LIMIT)


@dataclass(frozen=True)
class FileAnswer:
    result: dict[str, Any]  # the model's
    used: list[FileRef]
    pdf: bool  # every file is a PDF
    open_items: list[Item]


async def _check_budget(ctx: AppContext) -> None:
    """BudgetExceeded when the day's calls or this person's tokens are out (the call itself checks again): a file that
    will not be read is not downloaded."""
    if await ctx.llm.budget_exhausted():
        raise BudgetExceeded("no paid calls left today")
    await ctx.llm._within_limits()


async def _read(ctx: AppContext, msg: IncomingMessage, files: list[FileRef]) -> FileAnswer | str:
    """The model's answer to one message's files, or the notice of what went wrong. The bytes live only here, within
    the gate, from the download to the answer; nothing is said to the chat meanwhile (a send may wait out a flood
    limit)."""
    taken: list[FileRef] = []
    weight = 0
    notice = IMAGE_TOO_BIG
    for file in files[:MAX_ALBUM_FILES]:
        if (file.size or 0) > (pdf_limit(ctx) if file.is_pdf else IMAGE_LIMIT):
            notice = PDF_TOO_BIG if file.is_pdf else IMAGE_TOO_BIG
            continue
        if taken and weight + _weight(file) > gate.PART:
            continue  # an album over the model's request: it would be refused whole
        taken.append(file)
        weight += _weight(file)
    if not taken:
        return notice

    async def load() -> Loaded | str:
        failed = notice
        blocks: list[dict[str, Any]] = []
        used: list[FileRef] = []
        pdf = True
        for file in taken:
            got = await _fetch(ctx, file)
            if isinstance(got, str):
                failed = got
                continue
            blocks.append(got[0])
            used.append(file)
            pdf = pdf and got[1] == PDF
        return (blocks, used, pdf) if blocks else failed

    return await _ask(ctx, msg, weight, load, len(taken))


Loaded = tuple[list[dict[str, Any]], list[FileRef], bool]  # the model's blocks, their files, all of them PDFs


async def _ask(ctx: AppContext, msg: IncomingMessage, weight: int,
               load: Callable[[], Awaitable[Loaded | str]], files: int) -> FileAnswer | str:
    """The model's answer to the `files` files `load` gives (at most `weight` bytes), within a guest's files a day,
    the gate and the budget."""
    verdict = await ceilings.count(ctx, "files", files)
    if verdict != ceilings.OK:
        return FILES_DONE if verdict == ceilings.FIRST else FILES_QUIET
    try:
        async with GATE.place(ctx.owner.id, weight):
            await _check_budget(ctx)
            got = await load()
            if isinstance(got, str):
                return got
            blocks, used, pdf = got
            open_items = await open_items_for(ctx, msg)
            content = [*blocks, {"type": "text", "text": await build_prompt_text(ctx, msg, used, open_items)}]
            result = await ctx.llm.complete(TASK, FILE_SCHEMA, "text", system=SYSTEM_PROMPT, content=content,
                                            effort="low")
            return FileAnswer(result, used, pdf, open_items)
    except gate.Busy:
        log.warning("a file waited over %.0f s", gate.WAIT_SECONDS)
        return BUSY
    except BudgetExceeded:
        return BUDGET
    except LLMError as exc:
        log.warning("file analysis failed: %s", type(exc).__name__)
        # the error and LLM._call's list of failures hold each other, and the request with them: out of memory now,
        # not at some later collection
        traceback.clear_frames(exc.__traceback__)
        # LLMRefused or a 4xx (the provider rejected this file) is not an outage: say so honestly.
        return FAILED if isinstance(exc, ProviderUnavailable) else UNREADABLE


async def read_bytes(ctx: AppContext, data: bytes, media_type: str) -> FileAnswer | str:
    """A file of the Mini App's «Учёба» screen (webapp/upload): its bytes came with the request, not from Telegram,
    and its first bytes must be the type it was sent as. The chat's gate, budget, prompt and failures; its message
    lives here only and is never stored: no name, no caption, no messages row."""
    file = FileRef("", "document" if media_type == PDF else "photo", len(data), media_type)
    msg = IncomingMessage(chat_id=ctx.chat_id, msg_id=0, thread_id=None, date=ctx.clock.now(), text="",
                          kind="miniapp")

    async def load() -> Loaded | str:
        got = checked(data, None, pdf_limit=pdf_limit(ctx)) if sniff_media_type(data) == media_type else UNSUPPORTED
        return got if isinstance(got, str) else ([got[0]], [file], got[1] == PDF)

    if media_type == PDF and len(data) > pdf_limit(ctx):  # refused before it counts as one of his files
        return PDF_TOO_BIG
    return await _ask(ctx, msg, len(data), load, 1)


async def study_file(ctx: AppContext, data: bytes, media_type: str) -> dict[str, Any] | str:
    """ctx.study_file: what the file gives the «Учёба» screen — the chat's own proposals as screen lines, stored as
    one chat_actions row that «Добавить» resolves — or the failure's word. Its dated items are only counted: they go
    to the plan from the chat."""
    got = await read_bytes(ctx, data, media_type)
    if isinstance(got, str):
        return WORDS.get(got, "failed")
    found, notes = await study_files.proposals(ctx, got.result.get("study"))
    action = await chat_actions.stored(ctx, chat_actions.bundle(found)) if found else None
    hidden = await study_files.hidden_words(ctx)

    def kept(keep: list[int]) -> Proposed:  # «Добавить» with ✕: the rows kept, from what the code checked here
        return chat_actions.bundle(study_files.kept(found, hidden, keep))

    return {"action": action, "lines": await study_files.lines(ctx, found), "notes": [unescape(n) for n in notes],
            "dated": sum(isinstance(raw, dict) for raw in got.result.get("items") or []), "kept": kept}


async def handle_file(ctx: AppContext, msg: IncomingMessage, file: FileRef) -> None:
    """Photo, screenshot or PDF outside docs: download, ask Claude, show the recorded lines."""
    await handle_files(ctx, msg, [file])


async def handle_files(ctx: AppContext, msg: IncomingMessage, files: list[FileRef], *,
                       chat_role: str | None = None) -> None:
    """One message or one album (msg.text is its caption): at most MAX_ALBUM_FILES files go to the model in a
    single call, and the answer, the cards and the close suggestion are one.
    chat_role: the file came to the chat with the bot (msg.topic is the plan topic it is recorded in): the answer
    is a receipt with «Не то», and an unread file's caption is not taken as a plan line."""
    await ctx.messages.upsert(msg)

    async def failed(notice: str) -> None:
        if notice:
            await reply(ctx, msg, notice)
        if chat_role is None:
            await caption_fallback(ctx, msg)
        else:  # the chat with the bot: the caption is a message there, not a plan line
            await chat_caption(ctx, replace(msg, topic=chat_role))

    try:
        got = await _read(ctx, msg, files)
    except Exception:  # a failure nobody foresaw: the sender has his answer, the error handler its line
        await failed(FAILED)
        raise
    if isinstance(got, str):
        await failed(got)
        return
    result, used = got.result, got.used
    skipped = len(files) - len(used)

    raws, segments = _segments_for(list(result.get("items") or []), msg)
    drafts = ctx.parser.to_drafts({"items": raws}, msg, segments)
    doc_type = clip(str(result.get("doc_type") or "файл").strip(), 60)
    for d in drafts:
        d.item.meta["via"] = "pdf" if got.pdf else "image"
        d.item.meta["doc_type"] = doc_type
    await study_format(ctx, msg.text, drafts, raws)
    # Taken at once, with a reaction; an open twin stays as it is.
    rec = await ctx.intake.track_external(msg, drafts)

    summary = clip(str(result.get("summary") or "").strip(), 300)
    head = f"📄 {escape(doc_type)}" + (f": {escape(summary)}" if summary else "")
    if skipped:
        head += f" (не взял файлов: {skipped})"
    if any(f.is_wide_photo for f in used):
        head += f"\n{WIDE}"
    try:  # the items are recorded already: a failure here must not cost the file its answer
        study = await study_files.offer(ctx, result.get("study"))
    except Exception:
        log.exception("study offer from a file failed")
        study = None
    answers: list[int | None] = []
    if chat_role is not None and (rec.created or rec.kept):
        answers.append(await capture.send_receipt(ctx, replace(msg, topic=chat_role), rec,
                                                  topic=msg.topic or "summary", head=head))
    elif not rec.created and study is not None:  # the file was for the «Учёба» screen: the offer is the answer
        answers.append(await reply(ctx, msg, f"{head}\n{study.text}", kb=study.kb))
        study = None
    elif not rec.created:
        answers.append(await reply(ctx, msg, f"{head}\n" + ("Это уже есть в плане." if rec.kept else "Дел не нашёл.")))
    if study is not None:
        answers.append(await reply(ctx, msg, study.text, kb=study.kb))
    if chat_role is not None:
        await _remember(ctx, msg, files, chat_role, answers)


async def _remember(ctx: AppContext, msg: IncomingMessage, files: list[FileRef], chat_role: str,
                    answers: list[int | None]) -> None:
    """The files behind each answer in the chat with the bot, for «проверь ещё раз» under it (read_again)."""
    payload = {"files": [asdict(f) for f in files], "kind": msg.kind, "topic": msg.topic, "chat_role": chat_role,
               "caption": msg.text}
    for answer in answers:
        if answer is not None:
            await ctx.pending.add(msg.chat_id, answer, capture_edits.FILE_PENDING, payload=payload)


async def read_again(ctx: AppContext, pending: PendingInput, msg: IncomingMessage) -> None:
    """The files of an answer once more, with their caption and his reply under the answer as the caption."""
    was = pending.payload
    caption = "\n".join(t for t in (str(was["caption"]).strip(), msg.text.strip()) if t)
    await handle_files(ctx, replace(msg, text=caption, kind=was["kind"], topic=was["topic"], reply_to_msg_id=None),
                       [FileRef(**f) for f in was["files"]], chat_role=was["chat_role"])


async def study_format(ctx: AppContext, caption: str, drafts: list[Draft], raws: list[dict[str, Any]]) -> None:
    """A study task from a file in his format: the subject (his, by the glossary) in its field, the title the
    task — the caption's name for it, else the card's, else a sibling's — with «, мягкий дд» / «, хард дд» when the
    deadline says which, and the task's link (the model's or the caption's) on every item of that task."""
    study = [d for d in drafts if d.item.topic == subjects.STUDY_ROLE or d.item.subject]
    if not study:
        return
    names = await subjects.names(ctx)
    glossary = await subjects.glossary(ctx)
    known = await subjects.words(ctx)
    said = [k for k, full in glossary.items() if full in names]
    found: dict[int, tuple[str, str | None]] = {}  # draft → (its own name or '', its link)
    for d in study:
        raw = raws[d.segment.idx] if d.segment.idx < len(raws) else {}
        item = d.item
        subject = canonical(item.subject, names, known) if item.subject else None
        item.subject = subject or named_in(f"{caption}\n{d.segment.text}", names, glossary, known)
        own = [deadlines.task_title(item.title)]
        if item.type == ItemType.DEADLINE:  # a card's task name, when his words name none («новый дд по матану»)
            own.append(deadlines.task_title(str(raw.get("title") or "")))
        name = next((n for n in own if deadlines.names_task(n, said)), "")
        url = str(raw.get("url") or "").strip()
        found[id(d)] = (name, url if url.startswith(("https://", "http://")) else None)
    # one task on the file: its name and link go to every item of it; several: each keeps its own
    tasks = {n for n, _ in found.values() if n}
    links = {u for _, u in found.values() if u}
    one = next(iter(tasks)) if len(tasks) == 1 else ""
    link = next(iter(links)) if len(links) == 1 and len(tasks) <= 1 else None
    caption_url = deadlines.first_url(caption)
    # a sibling's name on the same file, the last resort before the plain «дз»
    sibling = next((n for d in study if (n := deadlines.task_title(d.item.title))), "")
    for d in study:
        name, url = found[id(d)]
        # several tasks and this one unnamed: his words, never the card's raw deadline line
        name = (name or one or deadlines.task_title(d.item.title) or deadlines.task_title(caption)
                or sibling or "дз")
        kind = deadlines.deadline_kind(f"{d.item.title} {d.segment.text}")
        d.item.title = deadlines.his_format(name, kind)[:200]
        if url := url or link or caption_url:
            d.item.meta.setdefault("url", url)


async def close_answer(ctx: AppContext, item_id: int, *, close: bool, chat_id: int, msg_id: int,
                       stage: str | None = None) -> str:
    """Buttons of the close suggestion. Returns the toast; the suggestion message loses its buttons.

    stage: the item's stage when the suggestion was shown (None on old buttons: not checked)."""
    async with media_state(ctx).setdefault("close_lock", asyncio.Lock()):  # two taps never interleave
        return await _close_answer(ctx, item_id, close=close, chat_id=chat_id, msg_id=msg_id, stage=stage)


async def _close_answer(ctx: AppContext, item_id: int, *, close: bool, chat_id: int, msg_id: int,
                        stage: str | None) -> str:
    item = await ctx.items.get(item_id)
    if item is None:
        await ctx.tg.edit(msg_id, "Пункт уже удалён.", chat_id=chat_id)
        return "Пункт не найден"
    title = escape(item.title)
    if not close:
        await ctx.tg.edit(msg_id, f"Ок, «{title}» остаётся открытым.", chat_id=chat_id)
        return "Оставил"
    if not item.is_open:
        await ctx.tg.edit(msg_id, f"«{title}» уже закрыт.", chat_id=chat_id)
        return "Уже закрыт"
    if stage is not None and (item.stage or "") != stage:
        return "Уже отмечено"  # the stage moved since the suggestion (a double tap)
    saved = await ctx.actions.done(item_id)
    if saved.status == ItemStatus.DONE:
        note = f"✔️ «{title}» закрыт."
    else:
        note = f"✔️ «{title}»: следующая стадия — {escape(stage_label(saved.stage or ''))}."
    await ctx.tg.edit(msg_id, note, chat_id=chat_id)
    return "Закрыто"
