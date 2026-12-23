"""Media feature: xlsx goes through the ordinary text intake (its rows are lines); a broken file is reported."""

import asyncio
import io
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import openpyxl
import pytest

from planner.features.media import MediaFeature
from planner.features.media.files import FileRef
from planner.features.media import sheet_reader, sheets
from planner.features.media.sheet_reader import SheetText, sheet_to_text
from planner.features.media.sheets import read_apart
from planner.models import ItemType
from tests.fakes import CHAT, make_env, make_msg

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx(*sheets: tuple[str, list[list]]) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in sheets:
        ws = wb.create_sheet(title)
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _own_queue(monkeypatch):
    """A lock two files met at belongs to that event loop, and each test has its own."""
    monkeypatch.setattr(sheets, "_QUEUE", asyncio.Lock())


async def _env(db, clock):
    feature = MediaFeature()
    env = await make_env(db, clock, features=[feature])
    env.feature = feature
    return env


@pytest.mark.nonprod(plan_source="pin")
async def test_xlsx_goes_through_intake(db, clock):
    env = await _env(db, clock)
    env.tg.files["t"] = _xlsx(
        ("Задачи", [["Задача", "Срок"], ["отчёт по проекту", "23.10"], [], ["созвон с hr", None]]))
    env.llm.rules = {"Задача": None, "отчёт": {"type": "deadline", "date": "2026-10-23"}}
    await env.feature.handle(env.ctx, make_msg("", msg_id=52, thread_id=10, topic="summary", kind="doc"),
                             FileRef("t", "document", 100, None, "tasks.XLSX"))
    task, _, content = env.llm.calls[-1]
    assert task == "parse" and "[1] отчёт по проекту | 23.10" in content
    items = await env.ctx.items.by_source(CHAT, 52)
    assert [(i.title, i.type) for i in items] == [
        ("отчёт по проекту | 23.10", ItemType.DEADLINE), ("созвон с hr", ItemType.TASK),
    ]
    assert len(env.tg.reactions) == 1
    assert (await env.ctx.messages.get(CHAT, 52))["kind"] == "doc"


async def test_broken_xlsx_is_reported(db, clock):
    env = await _env(db, clock)
    env.tg.files["bad"] = b"not a zip at all"
    await env.feature.handle(env.ctx, make_msg("", msg_id=53, thread_id=10, topic="summary", kind="doc"),
                             FileRef("bad", "document", 100, XLSX_MIME, "plan.xlsx"))
    assert "Не смог открыть таблицу" in env.tg.sent[-1].text and env.llm.calls == []


def test_sheet_to_text_formats_cells_and_caps_rows():
    data = _xlsx(
        ("A", [["дата", "вес", "повт", "ok"], [datetime(2026, 11, 9), 2.5, 3.0, True], [None, None],
               ["x\ny", None, 1]]),
        ("B", [[f"строка {n}"] for n in range(10)]),
    )
    sheet = sheet_to_text(data, max_rows=6)
    assert sheet.rows == 6 and sheet.total == 13
    assert sheet.text.splitlines() == [
        "Лист «A»:", "дата | вес | повт | ok", "09.11.2026 | 2.5 | 3 | да", "x y |  | 1",
        "Лист «B»:", "строка 0", "строка 1", "строка 2",
    ]


# --- a small file never holds a thread or the memory of the process ---


STRINGS = (b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.'
           b'spreadsheetml.sharedStrings+xml"/>')


def _repacked(parts: dict[str, str]) -> bytes:
    """An xlsx with some parts of its own, as a hand-made archive has them."""
    out = io.BytesIO()
    plain = io.BytesIO(_xlsx(("A", [["дз 7"]])))
    with zipfile.ZipFile(plain) as src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in src.namelist():
            if name not in parts:
                z.writestr(name, src.read(name).replace(b"</Types>", STRINGS + b"</Types>"))
        for name, body in {"xl/sharedStrings.xml": f"<sst {NS}/>", **parts}.items():
            z.writestr(name, body)
    return out.getvalue()


NS = ('xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
RELS = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{REL}/worksheet" Target="/xl/worksheets/sheet1.xml"/>'
        f'<Relationship Id="rId2" Type="{REL}/externalLink" Target="/xl/externalLinks/externalLink1.xml"/>'
        "</Relationships>")


def _workbook(sheets_count: int, external: int = 0) -> dict[str, str]:
    """The workbook part with that many references to its one sheet and its one external link."""
    tail = "<externalReferences>" + '<externalReference r:id="rId2"/>' * external + "</externalReferences>"
    return {"xl/workbook.xml": f"<workbook {NS}><sheets>" + '<sheet name="a" sheetId="1" r:id="rId1"/>' * sheets_count
            + "</sheets>" + (tail if external else "") + "</workbook>", "xl/_rels/workbook.xml.rels": RELS}


def _sheet(body: str) -> dict[str, str]:
    return {"xl/worksheets/sheet1.xml": f"<worksheet {NS}><sheetData>{body}</sheetData></worksheet>"}


def _heavy() -> bytes:
    """A few KB that ask for ~2.5 GB: one external link of a 9 MB name, parsed once per reference to it."""
    return _repacked({**_workbook(1, 400), "xl/externalLinks/externalLink1.xml":
                      f'<externalLink {NS}><externalBook r:id="rId1"><sheetNames><sheetName val="{"a" * 9_000_000}"/>'
                      "</sheetNames></externalBook></externalLink>",
                      "xl/externalLinks/_rels/externalLink1.xml.rels": RELS})


def _slow() -> bytes:
    """A few KB of hours: many sheets that are one part, with no dimension of its own."""
    return _repacked({**_workbook(20_000), **_sheet('<row r="1">' + "<c/>" * 200_000 + "</row>")})


def test_a_cell_at_the_far_corner_does_not_unroll_the_sheet():
    wb = openpyxl.Workbook()
    del wb["Sheet"]
    ws = wb.create_sheet("A")
    ws.cell(row=1, column=1, value="дз 7")
    ws.cell(row=1_048_576, column=16_384, value="x")
    out = io.BytesIO()
    wb.save(out)
    began = time.monotonic()
    sheet = sheet_to_text(out.getvalue())
    assert sheet.text == "дз 7" and time.monotonic() - began < 2


def test_many_sheets_of_far_cells_are_read_in_bounded_time():
    wb = openpyxl.Workbook()
    for n in range(30):
        wb.create_sheet(f"s{n}").cell(row=1_048_576, column=16_384, value="x")
    out = io.BytesIO()
    wb.save(out)
    began = time.monotonic()
    sheet_to_text(out.getvalue())
    assert time.monotonic() - began < 2


def test_a_file_that_takes_the_memory_is_refused():
    data = _heavy()
    assert len(data) < 100_000
    began = time.monotonic()
    with pytest.raises(sheets.TooBig):
        read_apart(data)
    assert time.monotonic() - began < sheets.READ_SECONDS  # its memory, not its time


def test_a_file_that_takes_the_time_is_refused(monkeypatch):
    monkeypatch.setattr(sheets, "READ_SECONDS", 2)
    data = _slow()
    assert len(data) < 100_000
    began = time.monotonic()
    with pytest.raises(sheets.TooBig):
        read_apart(data)
    assert time.monotonic() - began < 4


async def test_a_file_too_big_inside_is_answered_with_the_reason(db, clock):
    env = await _env(db, clock)
    env.tg.files["big"] = _heavy()
    await env.feature.handle(env.ctx, make_msg("", msg_id=54, thread_id=10, topic="summary", kind="doc"),
                             FileRef("big", "document", 100, XLSX_MIME, "plan.xlsx"))
    assert env.tg.sent[-1].text == sheets.TOO_BIG_INSIDE and env.llm.calls == []


def test_a_table_read_apart_is_the_table():
    data = _xlsx(("А «б»", [["дз 7", datetime(2026, 11, 9)], ["x\ny", 2.5]]))
    assert read_apart(data) == sheet_to_text(data) == SheetText("дз 7 | 09.11.2026\nx y | 2.5", 2, 2)


def test_the_reader_knows_no_secrets(monkeypatch, tmp_path):
    """It gets the file and the number of rows: no environment, nothing imported from the planner."""
    monkeypatch.setenv("BOT_TOKEN", "x")
    spy = tmp_path / "spy.py"
    spy.write_text("import json, os\n"
                   "print(json.dumps({'text': os.environ.get('BOT_TOKEN', ''), 'rows': 0, 'total': 0}))")
    monkeypatch.setattr(sheet_reader, "__file__", str(spy))
    assert read_apart(b"").text == ""


def test_the_reader_starts_at_any_memory_of_the_bot():
    """Linux counts the peak of the process before exec as the new one's: the limit must not look at it."""
    ballast = bytearray(2 * sheet_reader.MEMORY_LIMIT)
    ballast[::4096] = b"x" * len(ballast[::4096])
    assert read_apart(_xlsx(("A", [["дз 7"]]))).text == "дз 7"
    assert ballast


async def test_files_being_read_leave_the_loops_executor_free(db, clock, monkeypatch):
    """aiogram's sync filters and DNS run in the loop's default executor: five tables must not take it."""
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=5))
    env = await _env(db, clock)
    env.tg.files["t"] = _xlsx(("A", [["дз 7"]]))
    gate = threading.Event()

    def slow(data):
        gate.wait(5)
        return SheetText("", 0, 0)

    monkeypatch.setattr(sheets, "read_apart", slow)
    reading = [asyncio.create_task(env.feature.handle(
        env.ctx, make_msg("", msg_id=60 + n, thread_id=10, topic="summary", kind="doc"),
        FileRef("t", "document", 100, XLSX_MIME, "plan.xlsx"))) for n in range(5)]
    try:
        await asyncio.sleep(0.1)
        await asyncio.wait_for(asyncio.to_thread(lambda: None), 1)
    finally:
        gate.set()
        await asyncio.gather(*reading)


def test_a_long_cell_is_not_read_whole():
    long = "aa " * 3_000_000  # lxml refuses a text over 10 MB
    parts = {"xl/sharedStrings.xml": f"<sst {NS}><si><t>{long}</t></si></sst>",
             **_sheet("".join("<row>" + '<c t="s"><v>0</v></c>' * 200 + "</row>" for _ in range(5)))}
    sheet = read_apart(_repacked(parts))
    cells = sheet.text.replace("\n", " | ").split(" | ")
    assert len(cells) == 1000 and {len(c) for c in cells} == {sheet_reader.CELL_LIMIT}


@pytest.mark.parametrize("width,height,tabs", [(26, 1000, 5), (20, 10_000, 1)])
def test_an_ordinary_big_workbook_is_read(width, height, tabs):
    rows = [[f"строка {n}", *range(width - 1)] for n in range(height)]
    sheet = read_apart(_xlsx(*((f"Лист{t}", rows) for t in range(tabs))))
    seen = min(height, sheet_reader.SCAN_ROWS)
    assert sheet.rows == sheets.TEXT_ROWS and sheet.total == seen * tabs and sheet.cut == (seen < height)


def test_columns_not_looked_at_are_said():
    assert sheet_to_text(_xlsx(("A", [list(range(sheet_reader.SCAN_COLS + 1))]))).cut
    assert not sheet_to_text(_xlsx(("A", [list(range(sheet_reader.SCAN_COLS))]))).cut


def test_the_empty_rows_of_one_sheet_do_not_hide_the_next():
    wb = openpyxl.Workbook()
    del wb["Sheet"]
    for name in ("A", "B", "C"):
        ws = wb.create_sheet(name)
        ws.cell(row=1, column=1, value=f"дз {name}")
        ws.cell(row=5000, column=1).number_format = "0.00"  # formatted and empty, far below
    out = io.BytesIO()
    wb.save(out)
    sheet = sheet_to_text(out.getvalue())
    assert [line for line in sheet.text.splitlines() if line.startswith("дз")] == ["дз A", "дз B", "дз C"]
    assert sheet.cut  # it did not look at the rows below: said, not silent


async def test_a_sheet_not_looked_at_whole_is_said(db, clock):
    env = await _env(db, clock)
    env.tg.files["t"] = _xlsx(("A", [["отчёт 23.10"], *([[None]] * sheets.SCAN_ROWS), ["созвон 24.10"]]))
    env.llm.rules = {"отчёт": {"type": "deadline", "date": "2026-10-23"}}
    await env.feature.handle(env.ctx, make_msg("", msg_id=55, thread_id=10, topic="summary", kind="doc"),
                             FileRef("t", "document", 100, XLSX_MIME, "plan.xlsx"))
    assert any(f"первые {sheets.SCAN_ROWS} строк" in (m.text or "") for m in env.tg.sent)


# --- a file waiting its turn is not in the bot's memory ---


class _Downloads:
    """ctx.tg.download of many files; `held` counts the files downloaded and not read yet."""

    def __init__(self, monkeypatch, env, first=None):
        self.held = self.most = 0
        self.asked: list[str] = []
        self.first = first  # what the first download does instead of giving its file
        env.tg.download = self.download
        monkeypatch.setattr(sheets, "read_apart", self.read)

    async def download(self, file_id):
        self.asked.append(file_id)
        if self.first is not None and len(self.asked) == 1:
            await self.first()
        self.held += 1
        self.most = max(self.most, self.held)
        await asyncio.sleep(0)
        return b"xlsx"

    def read(self, data):
        time.sleep(0.01)
        self.held -= 1
        return SheetText("", 0, 0)


def _send(env, n):
    return asyncio.create_task(env.feature.handle(
        env.ctx, make_msg("", msg_id=70 + n, thread_id=10, topic="summary", kind="doc"),
        FileRef(f"f{n}", "document", 100, XLSX_MIME, "plan.xlsx")))


async def test_files_waiting_their_turn_are_not_downloaded(db, clock, monkeypatch):
    env = await _env(db, clock)
    tg = _Downloads(monkeypatch, env)
    await asyncio.wait_for(asyncio.gather(*(_send(env, n) for n in range(12))), 5)
    assert tg.most == 1
    assert [m.text for m in env.tg.sent] == [sheets.EMPTY] * 12  # each still has its answer


async def test_a_failed_download_lets_the_next_file_in(db, clock, monkeypatch):
    env = await _env(db, clock)

    async def fail():
        await asyncio.sleep(0.05)
        raise OSError("network")

    tg = _Downloads(monkeypatch, env, fail)
    await asyncio.wait_for(asyncio.gather(*(_send(env, n) for n in range(3))), 5)
    assert tg.most == 1
    assert sorted(m.text for m in env.tg.sent) == sorted([sheets.DOWNLOAD_FAILED, sheets.EMPTY, sheets.EMPTY])


async def test_a_cancelled_file_lets_the_next_one_in(db, clock, monkeypatch):
    env = await _env(db, clock)
    tg = _Downloads(monkeypatch, env, lambda: asyncio.sleep(3600))
    holder, waiting, last = (_send(env, n) for n in range(3))
    await asyncio.sleep(0.1)
    assert tg.asked == ["f0"]
    waiting.cancel()  # one that waits its turn, and the one that has it
    holder.cancel()
    await asyncio.wait_for(last, 5)
    assert tg.asked == ["f0", "f2"] and [m.text for m in env.tg.sent] == [sheets.EMPTY]


async def test_a_download_that_hangs_does_not_keep_the_queue(db, clock, monkeypatch):
    env = await _env(db, clock)
    monkeypatch.setattr(sheets, "DOWNLOAD_SECONDS", 0.2, raising=False)
    _Downloads(monkeypatch, env, lambda: asyncio.sleep(3600))
    await asyncio.wait_for(asyncio.gather(_send(env, 0), _send(env, 1)), 5)
    assert sorted(m.text for m in env.tg.sent) == sorted([sheets.DOWNLOAD_FAILED, sheets.EMPTY])
