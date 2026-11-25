"""xlsx: openpyxl turns the sheet into a compact text table that goes through the usual text intake."""

from __future__ import annotations

import asyncio
import io
import logging
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Any

import openpyxl

from planner.features.media.files import FileRef, caption_fallback, reply
from planner.services.chat import chat_text
from planner.services.dispatch import dispatch_text

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage

log = logging.getLogger(__name__)

TEXT_ROWS = 60
CELL_LIMIT = 100
SCAN_ROWS = 2000
SCAN_SHEETS = 50
SCAN_COLS = 200
UNPACKED_LIMIT = 16 * 1024 * 1024
TAGS_LIMIT = 1_000_000
PARTS_LIMIT = 500
CHUNK = 64 * 1024
_DOCTYPE = tuple("<!DOCTYPE".encode(e) for e in ("ascii", "utf-16-le", "utf-16-be"))
# Tables are read one at a time on a thread of their own: the loop's default executor runs aiogram's sync filters, DNS
_READER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="xlsx")
CHAT_CHARS = 4000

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

OPEN_FAILED = "Не смог открыть таблицу: файл повреждён или это не xlsx."
TOO_BIG_INSIDE = "Таблица слишком большая: пришли её часть."
EMPTY = "Таблица пустая."
DOWNLOAD_FAILED = "Не смог скачать файл из Telegram, попробуй ещё раз."


class TooBig(Exception):
    pass


@dataclass(frozen=True)
class SheetText:
    text: str
    rows: int  # rows included in text
    total: int  # non-empty rows among those looked at
    cut: bool = False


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


def _check(data: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = archive.infolist()
        if len(parts) > PARTS_LIMIT or sum(p.file_size for p in parts) > UNPACKED_LIMIT:
            raise TooBig
        tags = 0
        for part in parts:
            tail = b""
            with archive.open(part) as f:
                while chunk := f.read(CHUNK):
                    if any(word in tail + chunk for word in _DOCTYPE):
                        raise TooBig
                    tags += chunk.count(b"<") + chunk.count(b"=")
                    if tags > TAGS_LIMIT:
                        raise TooBig
                    tail = chunk[-32:]


def sheet_to_text(data: bytes, max_rows: int = TEXT_ROWS) -> SheetText:
    """All sheets as 'a | b | c' lines; empty rows are skipped, at most max_rows rows are kept."""
    _check(data)
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        lines: list[str] = []
        rows = total = 0
        several = len(wb.worksheets) > 1
        cut = len(wb.worksheets) > SCAN_SHEETS
        for ws in wb.worksheets[:SCAN_SHEETS]:
            titled = False
            for seen, values in enumerate(ws.iter_rows(max_row=SCAN_ROWS + 1, max_col=SCAN_COLS, values_only=True)):
                if seen == SCAN_ROWS:
                    cut = True
                    break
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
        return SheetText("\n".join(lines), rows, total, cut)
    finally:
        wb.close()


async def _read(ctx: AppContext, msg: IncomingMessage, file: FileRef) -> SheetText | None:
    """The table as text; None after the short notice of what went wrong (the caption still counts)."""
    try:
        data = await ctx.tg.download(file.file_id)
    except Exception as exc:  # noqa: BLE001 - any Telegram/network failure ends with a short notice
        log.warning("xlsx download failed: %s", type(exc).__name__)
        await reply(ctx, msg, DOWNLOAD_FAILED)
        await caption_fallback(ctx, msg)
        return None
    try:
        sheet = await asyncio.get_running_loop().run_in_executor(_READER, sheet_to_text, data, TEXT_ROWS)
    except TooBig:
        log.warning("xlsx refused: too big inside")
        await reply(ctx, msg, TOO_BIG_INSIDE)
        await caption_fallback(ctx, msg)
        return None
    except Exception as exc:  # noqa: BLE001 - openpyxl raises many kinds of errors on broken files
        log.warning("xlsx open failed: %s", type(exc).__name__)
        await reply(ctx, msg, OPEN_FAILED)
        await caption_fallback(ctx, msg)
        return None
    if not sheet.text:
        await reply(ctx, msg, EMPTY)
        await caption_fallback(ctx, msg)
        return None
    return sheet


def _body(msg: IncomingMessage, sheet: SheetText) -> str:
    caption = msg.text.strip()
    return f"{caption}\n{sheet.text}" if caption else sheet.text


async def _said_big(ctx: AppContext, msg: IncomingMessage, sheet: SheetText) -> None:
    if sheet.total > sheet.rows:
        await reply(ctx, msg, f"Таблица большая: разобрал первые {sheet.rows} строк из {sheet.total}.")
    elif sheet.cut:
        await reply(ctx, msg, f"Таблица большая: смотрел первые {SCAN_ROWS}…")


async def handle_xlsx(ctx: AppContext, msg: IncomingMessage, file: FileRef) -> None:
    sheet = await _read(ctx, msg, file)
    if sheet is None:
        return
    # A table is just text: rows become segments of the usual intake. A file never answers a prompt.
    await dispatch_text(ctx, replace(msg, text=_body(msg, sheet), struck=[], reply_to_msg_id=None, file_name=file.name))
    await _said_big(ctx, msg, sheet)


def _cut(sheet: SheetText, limit: int) -> SheetText:
    """The first rows of the table up to `limit` characters (a row longer than that alone: clipped); a sheet's
    «Лист …» line is no row."""
    kept: list[str] = []
    size = rows = 0
    for line in sheet.text.split("\n"):
        if size + len(line) + 1 > limit:
            if not rows:
                kept.append(line[: max(limit - size - 1, 0)])
                rows = 1
            break
        kept.append(line)
        size += len(line) + 1
        rows += 0 if line.startswith("Лист «") else 1
    return SheetText("\n".join(kept), rows, sheet.total, sheet.cut)


async def chat_xlsx(ctx: AppContext, msg: IncomingMessage, file: FileRef) -> None:
    sheet = await _read(ctx, msg, file)
    if sheet is None:
        return
    sheet = _cut(sheet, CHAT_CHARS)
    said = " ".join(f"{msg.text.strip()} [таблица {file.name or 'xlsx'}: {sheet.rows} строк]".split())
    await chat_text(ctx, replace(msg, text=_body(msg, sheet), reply_to_msg_id=None, file_name=file.name), said=said)
    await _said_big(ctx, msg, sheet)
