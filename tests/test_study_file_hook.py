"""The media feature's study_file hook: a file of the Mini App's «Учёба»
screen comes as bytes, not a Telegram file id; the chat's reader reads it (the same gate, budget and prompt), the
code's proposals check every line, and the offer is one chat_actions row «Добавить» resolves. Nothing of the file is
kept: no messages row, no file name."""

import json


from planner.features.media import study_files, vision
from planner.llm.base import BudgetExceeded
from planner.services.chat_actions.base import Proposed
from tests.fakes import make_env
from tests.test_study_files import JPEG_BYTES, LECTURE, PRACTICE, ZOOM, _env

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
ZOOM2 = "https://us02web.zoom.us/j/444555666?pwd=fakeFAKE2"  # made up


def _answer(study, items=()):
    return lambda content: {"doc_type": "скриншот", "summary": "Ссылки", "items": list(items),
                            "closes_item_id": None, "study": study}


async def test_the_media_feature_sets_the_hook_and_a_context_without_it_has_none(db, clock, tmp_path):
    box = await _env(db, clock)
    assert box.ctx.study_file is vision.study_file
    from planner.db import Database

    other = Database(str(tmp_path / "bare.db"))
    await other.connect()
    try:
        bare = await make_env(other, clock)
        assert bare.ctx.study_file is None
    finally:
        await other.close()


async def test_bytes_are_read_as_a_file_and_the_offer_is_one_stored_action(db, clock):
    box = await _env(db, clock)
    box.llm.responses["media_file"] = _answer({"links": [{"class": LECTURE, "url": ZOOM},
                                                         {"class": PRACTICE, "url": ZOOM2}]})
    got = await box.ctx.study_file(box.ctx, JPEG_BYTES, "image/jpeg")
    assert isinstance(got, dict)
    assert [(r["kind"], r["text"]) for r in got["lines"]] == [("link", LECTURE), ("link", PRACTICE)]
    assert got["lines"][0]["head"] == "Ссылка · Zoom"
    row = await box.ctx.db.fetchone("SELECT kind, state FROM chat_actions WHERE id = ?", (got["action"],))
    assert (row["kind"], row["state"]) == ("bundle", "pending")
    (call,) = [c for t, _, c in box.llm.calls if t == "media_file"]
    assert call[0]["type"] == "image" and call[0]["source"]["media_type"] == "image/jpeg"
    assert "Файл: фото" in call[-1]["text"]  # no name: none came
    assert await box.ctx.db.fetchval("SELECT COUNT(*) FROM messages") == 0
    assert await box.ctx.kv.get("class_links") in (None, {})  # nothing before «Добавить»


async def test_a_pdf_goes_as_a_document(db, clock):
    box = await _env(db, clock)
    box.llm.responses["media_file"] = _answer({"links": [{"class": LECTURE, "url": ZOOM}]})
    got = await box.ctx.study_file(box.ctx, b"%PDF-1.4 fake", "application/pdf")
    assert isinstance(got, dict) and len(got["lines"]) == 1
    (call,) = [c for t, _, c in box.llm.calls if t == "media_file"]
    assert call[0]["type"] == "document" and "Файл: документ" in call[-1]["text"]


async def test_bytes_that_are_not_the_type_are_refused_without_a_call(db, clock):
    box = await _env(db, clock)
    assert await box.ctx.study_file(box.ctx, PNG_BYTES, "application/pdf") == "type"
    assert await box.ctx.study_file(box.ctx, b"GIF89a....", "image/png") == "type"
    assert not box.llm.calls


async def test_the_budget_is_checked_before_the_call(db, clock, monkeypatch):
    box = await _env(db, clock)

    async def spent():
        raise BudgetExceeded("tokens")

    monkeypatch.setattr(box.ctx.llm, "_within_limits", spent)
    assert await box.ctx.study_file(box.ctx, JPEG_BYTES, "image/jpeg") == "budget"
    assert not box.llm.calls


async def test_a_file_with_nothing_for_the_screen_counts_its_dated_items(db, clock):
    box = await _env(db, clock)
    deadline = {"type": "deadline", "title": "лаба 3", "date": "2026-10-20"}
    box.llm.responses["media_file"] = _answer(None, items=[deadline, deadline])
    got = await box.ctx.study_file(box.ctx, JPEG_BYTES, "image/jpeg")
    assert isinstance(got, dict) and got.pop("kept")([]) is not None  # ✕ on every row: an empty bundle
    assert got == {"action": None, "lines": [], "notes": [], "dated": 2}
    assert await box.ctx.db.fetchval("SELECT COUNT(*) FROM chat_actions") == 0


async def test_lines_are_one_per_class_link_word_and_the_lab_day(db, clock):
    box = await _env(db, clock)
    await box.ctx.kv.set("study_hide", ["физра"])
    classes = [{"title": "Китайский язык", "day": "sat", "start": "10:00", "end": "11:30"},
               {"title": "Йога", "day": "thu", "start": "18:00", "end": "19:30"}]
    found = [Proposed("class_link", f"{ZOOM} {LECTURE}"),
             Proposed("add_classes", json.dumps(classes, ensure_ascii=False)),
             Proposed("hide_lessons", "чт python лаба"),
             Proposed("setting", 'study_hide ["физра", "иностранный язык"]'),
             Proposed("setting", 'lab_day "tue"')]
    assert [(r["kind"], r["head"], r["text"]) for r in await study_files.lines(box.ctx, found)] == [
        ("link", "Ссылка · Zoom", LECTURE),
        ("class", "Пара · сб 10:00–11:30", "Китайский язык"),
        ("class", "Пара · чт 18:00–19:30", "Йога"),
        ("hide", "Скрыть", "чт python лаба"),
        ("hide", "Скрыть", "иностранный язык"),  # the new word only
        ("lab_day", "День лаб · вт", ""),
    ]
