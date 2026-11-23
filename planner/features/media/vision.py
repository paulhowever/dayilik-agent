
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
from dataclasses import asdict, replace
from datetime import date
from html import escape
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.features.media.files import (
    IMAGE_LIMIT,
    PDF,
    VISION_IMAGE_TYPES,
    FileRef,
    caption_fallback,
    reply,
    sniff_media_type,
)
from planner.features.media import study_files
from planner.features.media.transcribe import media_state
from planner.llm.base import BudgetExceeded, LLMError, ProviderUnavailable
from planner.models import Item, ItemStatus, ItemType, stage_label
from planner.services import capture, capture_edits, subjects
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
    from planner.models import IncomingMessage
    from planner.repo.small import PendingInput
    from planner.services.parse import Draft

log = logging.getLogger(__name__)

TASK = "media_file"
MAX_OPEN_ITEMS = 80
MAX_ITEMS = 30
MAX_ALBUM_FILES = 3  # files of one album that go to the model together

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
UNSUPPORTED = "Этот формат не читаю (GIF, WebP и прочие): пришли фото, PNG, JPEG или PDF."
WIDE = "широкий скрин: лучше пришли как файл (без сжатия)"
IMAGE_TOO_BIG = "Картинка больше 5 МБ: пришли её как фото (Telegram сожмёт) или в PDF."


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


def valid_close_id(value: Any, open_items: list[Item]) -> Item | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return next((i for i in open_items if i.id == value), None)


async def _fetch(ctx: AppContext, file: FileRef) -> tuple[bytes, str] | str:
    if not file.is_pdf and (file.size or 0) > IMAGE_LIMIT:
        return IMAGE_TOO_BIG
    try:
        data = await ctx.tg.download(file.file_id)
    except Exception as exc:  # noqa: BLE001 - any Telegram/network failure ends with a short notice
        log.warning("file download failed: %s", type(exc).__name__)
        return DOWNLOAD_FAILED
    declared = file.mime if file.mime in VISION_IMAGE_TYPES or file.mime == PDF else None
    media_type = sniff_media_type(data) or declared
    if media_type not in VISION_IMAGE_TYPES and media_type != PDF:
        return UNSUPPORTED
    if media_type != PDF and len(data) > IMAGE_LIMIT:
        return IMAGE_TOO_BIG
    return data, media_type


async def handle_file(ctx: AppContext, msg: IncomingMessage, file: FileRef) -> None:
    await handle_files(ctx, msg, [file])


async def handle_files(ctx: AppContext, msg: IncomingMessage, files: list[FileRef], *,
                       chat_role: str | None = None) -> None:
    """One message or one album (msg.text is its caption): at most MAX_ALBUM_FILES files go to the model in a
    single call, and the answer, the cards and the close suggestion are one.
    chat_role: the file came to the chat with the bot (msg.topic is the plan topic it is recorded in): the answer
    is a receipt with «Не то», and an unread file's caption is not taken as a plan line."""
    await ctx.messages.upsert(msg)

    async def fallback() -> None:
        if chat_role is None:
            await caption_fallback(ctx, msg)

    blocks: list[dict[str, Any]] = []
    media_types: list[str] = []
    used: list[FileRef] = []
    notices: list[str] = []
    for file in files[:MAX_ALBUM_FILES]:
        got = await _fetch(ctx, file)
        if isinstance(got, str):
            notices.append(got)
            continue
        blocks.append(file_block(*got))
        media_types.append(got[1])
        used.append(file)
    if not blocks:
        await reply(ctx, msg, notices[0])
        await fallback()
        return
    skipped = len(files) - len(blocks)
    media_type = PDF if all(t == PDF for t in media_types) else "image"

    open_items = await open_items_for(ctx, msg)
    content = [*blocks, {"type": "text", "text": await build_prompt_text(ctx, msg, used, open_items)}]
    try:
        result = await ctx.llm.complete(TASK, FILE_SCHEMA, "text", system=SYSTEM_PROMPT, content=content,
                                        effort="low")
    except BudgetExceeded:
        await reply(ctx, msg, BUDGET)
        await fallback()
        return
    except LLMError as exc:
        log.warning("file analysis failed: %s", type(exc).__name__)
        # LLMRefused or a 4xx (the provider rejected this file) is not an outage: say so honestly.
        await reply(ctx, msg, FAILED if isinstance(exc, ProviderUnavailable) else UNREADABLE)
        await fallback()
        return

    raws, segments = _segments_for(list(result.get("items") or []), msg)
    drafts = ctx.parser.to_drafts({"items": raws}, msg, segments)
    doc_type = clip(str(result.get("doc_type") or "файл").strip(), 60)
    for d in drafts:
        d.item.meta["via"] = "pdf" if media_type == PDF else "image"
        d.item.meta["doc_type"] = doc_type
    await study_format(ctx, msg.text, drafts, raws)
    rec = await ctx.intake.track_external(msg, drafts)
    cards = bool(await ctx.kv.get("confirm_cards"))

    summary = clip(str(result.get("summary") or "").strip(), 300)
    head = f"📄 {escape(doc_type)}" + (f": {escape(summary)}" if summary else "")
    if skipped:
        head += f" (не взял файлов: {skipped})"
    if any(f.is_wide_photo for f in used):
        head += f"\n{WIDE}"
    target = valid_close_id(result.get("closes_item_id"), open_items)
    try:  # the items are recorded already: a failure here must not cost the file its answer
        study = await study_files.offer(ctx, result.get("study"))
    except Exception:
        log.exception("study offer from a file failed")
        study = None
    answers: list[int | None] = []
    if target is not None and cards:
        answers.append(await suggest_close(ctx, msg, target, head))
    elif chat_role is not None and (rec.created or rec.kept):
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
    was = pending.payload
    caption = "\n".join(t for t in (str(was["caption"]).strip(), msg.text.strip()) if t)
    await handle_files(ctx, replace(msg, text=caption, kind=was["kind"], topic=was["topic"], reply_to_msg_id=None),
                       [FileRef(**f) for f in was["files"]], chat_role=was["chat_role"])


async def study_format(ctx: AppContext, caption: str, drafts: list[Draft], raws: list[dict[str, Any]]) -> None:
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
        if item.type == ItemType.DEADLINE:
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


async def suggest_close(ctx: AppContext, msg: IncomingMessage, item: Item, head: str) -> int:
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        _btn(f"Закрыть «{clip(item.title, 28)}»", f"m:close:{item.id}:{item.stage or ''}"),
        _btn("Нет", f"m:keep:{item.id}"),
    ]])
    return await reply(ctx, msg, f"{head}…{escape(item.title)}…", kb=kb)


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
