
from __future__ import annotations

import asyncio
import io
import json
import logging
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

import openpyxl
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.features.media.files import FileRef, caption_fallback, reply
from planner.llm.base import BudgetExceeded, LLMError
from planner.models import Item, ItemStatus, ItemType
from planner.services.dispatch import dispatch_text
from planner.text.dates import WEEKDAY_KEYS, WEEKDAY_SHORT, fmt_day
from planner.text.redact import redact

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage

log = logging.getLogger(__name__)

TASK = "media_gym_xlsx"
GYM_ROWS = 200
TEXT_ROWS = 60
MAX_TRAININGS = 200
CELL_LIMIT = 100

SCHEMA = """
CREATE TABLE IF NOT EXISTS media_xlsx_batches (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    thread_id INTEGER,
    file_name TEXT,
    start_date TEXT NOT NULL,
    trainings TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'rejected')),
    card_msg_id INTEGER,
    created_at TEXT NOT NULL
);
"""

GYM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "trainings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "week": {"type": "integer"},
                    "weekday": {"type": "string", "enum": list(WEEKDAY_KEYS)},
                    "title": {"type": "string"},
                    "details": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                },
                "required": ["week", "weekday", "title", "details"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["trainings"],
    "additionalProperties": False,
}

GYM_PROMPT = """…
…
…
…
…
…
…"""

OPEN_FAILED = "Не смог открыть таблицу: файл повреждён или это не xlsx."
EMPTY = "Таблица пустая."
DOWNLOAD_FAILED = "Не смог скачать файл из Telegram, попробуй ещё раз."
NO_TRAININGS = "…"
LLM_FAILED = "…"
BUDGET = "…"


@dataclass(frozen=True)
class SheetText:
    text: str
    rows: int  # rows included in text
    total: int


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, datetime):
        return f"{value:%d.%m.%Y}" if value.time() == time() else f"{value:%d.%m.%Y %H:%M}"
    if isinstance(value, date):
        return f"{value:%d.%m.%Y}"
    if isinstance(value, time):
        return f"{value:%H:%M}"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:g}"
    text = " ".join(str(value).split())  # newlines inside a cell would split the row into segments
    return text if len(text) <= CELL_LIMIT else text[: CELL_LIMIT - 1] + "…"


def sheet_to_text(data: bytes, max_rows: int = GYM_ROWS) -> SheetText:
    """All sheets as 'a | b | c' lines; empty rows are skipped, at most max_rows rows are kept."""
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        lines: list[str] = []
        rows = total = 0
        several = len(wb.worksheets) > 1
        for ws in wb.worksheets:
            titled = False
            for values in ws.iter_rows(values_only=True):
                cells = [_cell(v) for v in values]
                while cells and not cells[-1]:
                    cells.pop()
                if not any(cells):
                    continue
                total += 1
                if rows >= max_rows:
                    continue
                if several and not titled:
                    lines.append(f"Лист «{ws.title}»:")
                    titled = True
                lines.append(" | ".join(cells))
                rows += 1
        return SheetText("\n".join(lines), rows, total)
    finally:
        wb.close()


def plan_start(day: date) -> date:
    return day + timedelta(days=(7 - day.weekday()) % 7)


def training_day(start: date, week: int, weekday: str) -> date:
    return start + timedelta(days=(week - 1) * 7 + WEEKDAY_KEYS.index(weekday))


def clean_trainings(raw: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for t in raw if isinstance(raw, list) else []:
        if not isinstance(t, dict):
            continue
        week, weekday, title = t.get("week"), t.get("weekday"), str(t.get("title") or "").strip()
        if isinstance(week, bool) or not isinstance(week, int) or not 1 <= week <= 52:
            continue
        if weekday not in WEEKDAY_KEYS or not title:
            continue
        details = t.get("details")
        result.append({
            "week": week, "weekday": weekday, "title": title[:100],
            "details": str(details).strip()[:500] if details else None,
        })
    result.sort(key=lambda t: (t["week"], WEEKDAY_KEYS.index(t["weekday"])))
    return result[:MAX_TRAININGS]


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _count(n: int) -> str:
    return f"{n} {_plural(n, '…', '…', '…')}"


def _span(trainings: list[dict[str, Any]], start: date, today: date) -> tuple[str, str]:
    days = sorted({t["weekday"] for t in trainings}, key=WEEKDAY_KEYS.index)
    dates = [training_day(start, t["week"], t["weekday"]) for t in trainings]
    names = ", ".join(WEEKDAY_SHORT[WEEKDAY_KEYS.index(d)] for d in days)
    return names, f"с {fmt_day(min(dates), today)} по {fmt_day(max(dates), today)}"


def summary_text(trainings: list[dict[str, Any]], start: date, today: date, sheet: SheetText) -> str:
    names, span = _span(trainings, start, today)
    lines = [f"…{_count(len(trainings))}…{names}, {span}"]
    first = [t for t in trainings if t["week"] == trainings[0]["week"]]
    preview = "; ".join(f"{WEEKDAY_SHORT[WEEKDAY_KEYS.index(t['weekday'])]} — {escape(t['title'])}" for t in first)
    lines.append(f"Неделя {trainings[0]['week']}: {preview}")
    if sheet.total > sheet.rows:
        lines.append(f"…{sheet.rows} строк из {sheet.total}.")
    return "\n".join(lines)


async def handle_xlsx(ctx: AppContext, msg: IncomingMessage, file: FileRef) -> None:
    try:
        data = await ctx.tg.download(file.file_id)
    except Exception as exc:  # noqa: BLE001 - any Telegram/network failure ends with a short notice
        log.warning("xlsx download failed: %s", type(exc).__name__)
        await reply(ctx, msg, DOWNLOAD_FAILED)
        await caption_fallback(ctx, msg)
        return
    gym = msg.topic == "gym"
    try:
        sheet = await asyncio.to_thread(sheet_to_text, data, GYM_ROWS if gym else TEXT_ROWS)
    except Exception as exc:  # noqa: BLE001 - openpyxl raises many kinds of errors on broken files
        log.warning("xlsx open failed: %s", type(exc).__name__)
        await reply(ctx, msg, OPEN_FAILED)
        await caption_fallback(ctx, msg)
        return
    if not sheet.text:
        await reply(ctx, msg, EMPTY)
        await caption_fallback(ctx, msg)
        return
    if gym:
        await gym_plan(ctx, msg, file, sheet)
        return
    caption = msg.text.strip()
    body = f"{caption}\n{sheet.text}" if caption else sheet.text
    await dispatch_text(ctx, replace(msg, text=body, struck=[], reply_to_msg_id=None, file_name=file.name))
    if sheet.total > sheet.rows:
        await reply(ctx, msg, f"Таблица большая: разобрал первые {sheet.rows} строк из {sheet.total}.")


async def gym_plan(ctx: AppContext, msg: IncomingMessage, file: FileRef, sheet: SheetText) -> int | None:
    await ctx.messages.upsert(msg)
    gym_days = await ctx.kv.get("gym_days") or ["tue", "thu"]
    defaults = ", ".join(WEEKDAY_SHORT[WEEKDAY_KEYS.index(d)] for d in gym_days if d in WEEKDAY_KEYS)
    content = redact("\n".join([
        f"Файл: {file.name or '…'}",
        f"…{msg.text.strip() or '…'}",
        f"…{defaults}",
        "",
        "…",
        sheet.text,
    ]))
    try:
        result = await ctx.llm.complete(TASK, GYM_SCHEMA, "text", system=GYM_PROMPT, content=content, effort="low")
    except BudgetExceeded:
        await reply(ctx, msg, BUDGET)
        return None
    except LLMError as exc:
        log.warning("gym plan failed: %s", type(exc).__name__)
        await reply(ctx, msg, LLM_FAILED)
        return None
    trainings = clean_trainings(result.get("trainings"))
    if not trainings:
        await reply(ctx, msg, NO_TRAININGS)
        return None

    start = plan_start(ctx.clock.local(msg.date).date())
    batch_id = await ctx.db.execute(
        "INSERT INTO media_xlsx_batches (chat_id, msg_id, thread_id, file_name, start_date, trainings, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (msg.chat_id, msg.msg_id, msg.thread_id, file.name, start.isoformat(),
         json.dumps(trainings, ensure_ascii=False), ctx.clock.now().isoformat()),
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="…", callback_data=f"m:xlsx_ok:{batch_id}"),
        InlineKeyboardButton(text="Отклонить", callback_data=f"m:xlsx_no:{batch_id}"),
    ]])
    card_id = await reply(ctx, msg, summary_text(trainings, start, ctx.clock.today(), sheet), kb=kb)
    await ctx.db.execute("UPDATE media_xlsx_batches SET card_msg_id = ? WHERE id = ?", (card_id, batch_id))
    return batch_id


def _training_item(row: Any, batch_id: int, idx: int, t: dict[str, Any], start: date, ctx: AppContext) -> Item:
    day = training_day(start, t["week"], t["weekday"])
    meta: dict[str, Any] = {"training": True, "xlsx_batch": batch_id, "week": t["week"]}
    if t.get("details"):
        meta["details"] = t["details"]
    return Item(
        type=ItemType.EVENT, title=t["title"], status=ItemStatus.PROPOSED, topic="gym",
        start_at=datetime.combine(day, time(), tzinfo=ctx.clock.tz), all_day=True,
        source_chat_id=row["chat_id"], source_msg_id=row["msg_id"], source_thread_id=row["thread_id"],
        source_line_hash=f"xlsx:{batch_id}:{idx}", meta=meta,
    )


async def decide_batch(ctx: AppContext, batch_id: int, *, accept: bool) -> str:
    created: list[Item] = []
    row = None
    async with ctx.actions.group("accept" if accept else "reject", actor="user") as g:
        row = await ctx.db.fetchone("SELECT * FROM media_xlsx_batches WHERE id = ?", (batch_id,))
        if row is None or row["status"] != "pending":
            pass
        elif accept:
            start = date.fromisoformat(row["start_date"])
            for idx, t in enumerate(json.loads(row["trainings"])):
                draft = await g.save(None, _training_item(row, batch_id, idx, t, start, ctx), "create")
                created.append(await g.save(draft, draft.copy(status=ItemStatus.ACTIVE), "accept"))
            await ctx.db.execute("UPDATE media_xlsx_batches SET status = 'accepted' WHERE id = ?", (batch_id,))
        else:
            await ctx.db.execute("UPDATE media_xlsx_batches SET status = 'rejected' WHERE id = ?", (batch_id,))
    if row is None:
        return "…"
    if row["status"] != "pending":
        return "…"
    if accept:
        trainings = json.loads(row["trainings"])
        _, span = _span(trainings, date.fromisoformat(row["start_date"]), ctx.clock.today())
        note = f"…{_count(len(created))} {span}…"
    else:
        note = "…"
    if row["card_msg_id"]:
        await ctx.tg.edit(row["card_msg_id"], note, chat_id=row["chat_id"])
    return "Принято" if accept else "Отклонено"
