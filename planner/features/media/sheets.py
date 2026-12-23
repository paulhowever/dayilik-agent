"""xlsx: openpyxl turns the sheet into a compact text table that goes through the usual text intake."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import TYPE_CHECKING

from planner.features.media import sheet_reader
from planner.features.media.files import FileRef, caption_fallback, reply
from planner.features.media.sheet_reader import SCAN_COLS, SCAN_ROWS, SCAN_SHEETS, TEXT_ROWS, SheetText
from planner.services.chat import chat_text
from planner.services.dispatch import dispatch_text

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage

log = logging.getLogger(__name__)

READ_SECONDS = 15  # of the process that reads a table: at a low priority, its start is a second of it
# Tables are read one at a time on a thread of their own: the loop's default executor runs aiogram's sync filters, DNS
_READER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="xlsx")
# And one at a time from the download on: a file waiting its turn is not in the bot's memory (dozens of big files
# held there at once would exhaust it)
_QUEUE = asyncio.Lock()
DOWNLOAD_SECONDS = 90  # the whole download, getFile too: one that hangs does not keep the queue
# A table in a chat goes to the chat model whole and its dialog memory resends it: rows up to this many characters
# (60 rows × 40 cells can be ~200 thousand characters, over a guest's day of tokens in one call)
CHAT_CHARS = 4000

# No longer written (the gym training-plan flow is gone: gym is a topic the bot does not read). The table stays so
# that a deployed database and a fresh one have the same shape; dropping it is a
# migration of its own.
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
    """The table takes too much memory or time."""


def read_apart(data: bytes, max_rows: int = TEXT_ROWS) -> SheetText:
    """The table, read in a process of its own (sheet_reader): it dies of a bad file, the bot does not."""
    try:
        done = subprocess.run([sys.executable, "-I", sheet_reader.__file__, str(max_rows)], input=data, env={},
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=READ_SECONDS, check=False)
    except subprocess.TimeoutExpired as exc:
        raise TooBig from exc
    if done.returncode == sheet_reader.TOO_BIG_CODE or done.returncode < 0:  # below zero: killed (no memory left)
        raise TooBig
    done.check_returncode()
    return SheetText(**json.loads(done.stdout))


async def _take(ctx: AppContext, file: FileRef) -> SheetText | str:
    """The table, or the notice of what went wrong. The file's bytes live only here, one file of the process at a
    time; nothing is said to the chat meanwhile (a send may wait out a flood limit)."""
    async with _QUEUE:
        try:
            async with asyncio.timeout(DOWNLOAD_SECONDS):
                data = await ctx.tg.download(file.file_id)
        except Exception as exc:  # noqa: BLE001 - any Telegram/network failure ends with a short notice
            log.warning("xlsx download failed: %s", type(exc).__name__)
            return DOWNLOAD_FAILED
        try:
            sheet = await asyncio.get_running_loop().run_in_executor(_READER, read_apart, data)
        except TooBig:
            log.warning("xlsx refused: too much memory or time")
            return TOO_BIG_INSIDE
        except Exception as exc:  # noqa: BLE001 - a broken file, a reader that did not start
            log.warning("xlsx open failed: %s", type(exc).__name__)
            return OPEN_FAILED
    return sheet if sheet.text else EMPTY


async def _read(ctx: AppContext, msg: IncomingMessage, file: FileRef) -> SheetText | None:
    """The table as text; None after the short notice of what went wrong (the caption still counts)."""
    got = await _take(ctx, file)
    if isinstance(got, str):
        await reply(ctx, msg, got)
        await caption_fallback(ctx, msg)
        return None
    return got


def _body(msg: IncomingMessage, sheet: SheetText) -> str:
    caption = msg.text.strip()
    return f"{caption}\n{sheet.text}" if caption else sheet.text


async def _said_big(ctx: AppContext, msg: IncomingMessage, sheet: SheetText) -> None:
    if sheet.cut:
        await reply(ctx, msg, f"Таблица большая: смотрел первые {SCAN_ROWS} строк и {SCAN_COLS} столбцов на листе "
                              f"(листов — до {SCAN_SHEETS}), разобрал строк: {sheet.rows}.")
    elif sheet.total > sheet.rows:
        await reply(ctx, msg, f"Таблица большая: разобрал первые {sheet.rows} строк из {sheet.total}.")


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
    """A table in the chat of someone with no plan topics (a guest, the solo owner): its text is his message there,
    as if typed (the chat's capture records what it holds). Only its first rows up
    to CHAT_CHARS go, and the dialog keeps one line about the file, not the table."""
    sheet = await _read(ctx, msg, file)
    if sheet is None:
        return
    sheet = _cut(sheet, CHAT_CHARS)
    said = " ".join(f"{msg.text.strip()} [таблица {file.name or 'xlsx'}: {sheet.rows} строк]".split())
    await chat_text(ctx, replace(msg, text=_body(msg, sheet), reply_to_msg_id=None, file_name=file.name), said=said)
    await _said_big(ctx, msg, sheet)
