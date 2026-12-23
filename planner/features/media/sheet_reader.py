"""Reading of an xlsx in a process of its own: `python -I sheet_reader.py <rows>` takes the file on stdin and prints
the table as JSON. A file of a few KB can unroll to gigabytes or hours inside openpyxl, and no look at the archive
tells which one will: the process has a limit of memory, the caller has one of time.

Nothing of the planner is imported here, so the process is light and holds none of its secrets.
"""

from __future__ import annotations

import io
import json
import os
import resource
import sys
import threading
import time as clock
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import date, datetime, time
from typing import Any

TEXT_ROWS = 60
CELL_LIMIT = 100
CELL_READ = 1000  # characters of a cell looked at: its first CELL_LIMIT without the spaces and newlines
# What is looked at: the empty rows too, a sheet may be formatted to its last row
SCAN_SHEETS = 50
SCAN_ROWS = 2000  # in one sheet
SCAN_COLS = 200
MEMORY_LIMIT = 300 * 1024 * 1024  # the bot and whisper share the container's memory
ADDRESS_LIMIT = 2 * MEMORY_LIMIT  # the kernel's own bound: a single long call holds the watching thread
TOO_BIG_CODE = 3


@dataclass(frozen=True)
class SheetText:
    text: str
    rows: int  # rows included in text
    total: int  # non-empty rows among those looked at
    cut: bool = False  # some rows, columns or sheets were not looked at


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
    text = " ".join(str(value)[:CELL_READ].split())  # newlines inside a cell would split the row into segments
    return text if len(text) <= CELL_LIMIT else text[: CELL_LIMIT - 1] + "…"


def sheet_to_text(data: bytes, max_rows: int = TEXT_ROWS) -> SheetText:
    """All sheets as 'a | b | c' lines; empty rows are skipped, at most max_rows rows are kept."""
    import openpyxl  # here: under the limits of the process

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        lines: list[str] = []
        rows = total = 0
        several = len(wb.worksheets) > 1
        cut = len(wb.worksheets) > SCAN_SHEETS
        for ws in wb.worksheets[:SCAN_SHEETS]:
            titled = False
            for seen, values in enumerate(ws.iter_rows(max_row=SCAN_ROWS + 1, max_col=SCAN_COLS + 1, values_only=True)):
                if seen == SCAN_ROWS:
                    cut = True
                    break
                cut = cut or any(v is not None for v in values[SCAN_COLS:])
                cells = [_cell(v) for v in values[:SCAN_COLS]]
                while cells and not cells[-1]:
                    cells.pop()
                if not any(cells):
                    continue
                total += 1
                if rows >= max_rows:
                    continue
                if several and not titled:
                    lines.append(f"Лист «{_cell(ws.title)}»:")
                    titled = True
                lines.append(" | ".join(cells))
                rows += 1
        return SheetText("\n".join(lines), rows, total, cut)
    finally:
        wb.close()


def _memory() -> int:
    """Bytes of the process now. ru_maxrss on Linux starts at the parent's peak (exec keeps it): there /proc only."""
    with suppress(OSError):
        with open("/proc/self/statm", encoding="ascii") as f:
            return int(f.read().split()[1]) * resource.getpagesize()
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # macOS: bytes


def _watch() -> None:
    while _memory() < MEMORY_LIMIT:
        clock.sleep(0.02)
    os._exit(TOO_BIG_CODE)


def _limit() -> None:
    with suppress(OSError, ValueError):  # macOS takes no such limit
        resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_LIMIT, ADDRESS_LIMIT))
    with suppress(OSError):  # no memory left in the container: this process dies, not the bot
        with open("/proc/self/oom_score_adj", "w", encoding="ascii") as f:
            f.write("1000")
    os.nice(10)
    sys.modules["numpy"] = None  # type: ignore[assignment]  # openpyxl would import it: 30 MB for nothing
    threading.Thread(target=_watch, daemon=True).start()


def main() -> None:
    _limit()
    try:
        print(json.dumps(asdict(sheet_to_text(sys.stdin.buffer.read(), int(sys.argv[1])))))
    except MemoryError:
        os._exit(TOO_BIG_CODE)


if __name__ == "__main__":
    main()
