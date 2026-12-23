"""A guest's voice, photos and files:
his photos, PDFs and xlsx are read in his private chat as the owner's are in «бот», on his own model budget; a voice
message or another file is not: its caption is a message like typed text, and without one he gets one honest line."""

import io
from datetime import UTC, datetime, timedelta

import openpyxl
from aiogram.types import Chat, Document, Message, PhotoSize, User, Voice

from planner.features.media import MediaFeature
from tests.fakes import prod_guest_features
from tests.test_tenants import UID, feed, live_pair

NO_MEDIA = "пока не разбираю"
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 32


def _media(msg_id, *, caption=None, **content):
    return Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC),
                   chat=Chat(id=UID, type="private"), from_user=User(id=UID, is_bot=False, first_name="B"),
                   caption=caption, **content)


def _photo(msg_id, caption=None):
    return _media(msg_id, caption=caption, photo=[PhotoSize(file_id="p", file_unique_id="p", width=1, height=1)])


def _item(title, date):
    return {"type": "deadline", "title": title, "date": date, "start_time": None, "end_date": None, "end_time": None,
            "topic_guess": "", "subject": None, "stage": None, "confidence": 0.9, "source": title}


def _xlsx(*rows):
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(list(row))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


async def _with_media(db, clock, tmp_path, files):
    """The owner's media feature object is the guest's too, as packs.guest_features hands it over."""
    media = MediaFeature()
    e = await live_pair(db, clock, tmp_path, owner_features=[media], tenant_features=[media])

    async def download(file_id):
        return files[file_id]

    e.t.tg.download = download
    return e


async def test_voice_and_a_bare_photo_get_one_honest_line_without_the_media_feature(db, clock, tmp_path):
    e = await live_pair(db, clock, tmp_path, owner_features=[], tenant_features=[])
    try:
        await feed(e, _media(1, voice=Voice(file_id="v", file_unique_id="v", duration=3)))
        await feed(e, _photo(2))
        texts = [m.text for m in e.session.sends()]
        assert len(texts) == 2 and all(NO_MEDIA in t for t in texts)
        assert all(m.chat_id == UID for m in e.session.sends())
    finally:
        await e.t.db.close()
        await e.bot.session.close()


def test_a_guest_has_the_media_feature():
    assert "media" in {f.name for f in prod_guest_features()}


async def test_his_photo_is_read_and_recorded_with_a_receipt(db, clock, tmp_path):
    e = await _with_media(db, clock, tmp_path, {"p": JPEG_BYTES})
    e.t.llm.responses["media_file"] = lambda content: {
        "doc_type": "скан задания", "summary": "ДЗ", "items": [_item("дз 3", "2026-10-20")], "closes_item_id": None}
    try:
        await feed(e, _photo(3))
        (item,) = await e.t.items.by_source(UID, 3)
        assert item.title == "дз 3"
        assert [c[0] for c in e.t.llm.calls] == ["media_file"] and e.llm.calls == []  # his budget, not the owner's
        (receipt,) = [m for m in e.session.sends() if "📌" in (m.text or "")]
        assert receipt.chat_id == UID and "дз 3" in receipt.text
        assert not any(NO_MEDIA in (m.text or "") for m in e.session.sends())
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_his_voice_still_gets_the_honest_line(db, clock, tmp_path):
    e = await _with_media(db, clock, tmp_path, {})
    try:
        await feed(e, _media(4, voice=Voice(file_id="v", file_unique_id="v", duration=3)))
        (sent,) = e.session.sends()
        assert NO_MEDIA in sent.text and sent.chat_id == UID and e.t.llm.calls == []
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_the_caption_of_a_file_he_cannot_send_is_recorded_like_text(db, clock, tmp_path):
    e = await _with_media(db, clock, tmp_path, {})
    e.t.llm.rules = {"дз 2": {"type": "deadline", "title": "дз 2", "date": "2026-11-08"}}
    e.t.llm.responses["assistant"] = lambda content: {
        "text": "", "action": "none", "action_arg": "", "tool": "none", "tool_query": "", "tool_topic": "",
        "tool_from": "", "tool_to": "", "capture": "yes", "capture_topic": "summary", "capture_lines": "дз 2 до 8.11"}
    try:
        await feed(e, _media(5, caption="дз 2, срок до 8.11",
                             document=Document(file_id="d", file_unique_id="d", file_name="hw2.zip")))
        (item,) = await e.t.items.by_source(UID, 5)
        assert item.title == "дз 2"
        assert not any(NO_MEDIA in (m.text or "") for m in e.session.sends())
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_his_table_goes_to_his_chat_as_text(db, clock, tmp_path):
    e = await _with_media(db, clock, tmp_path, {"x": _xlsx(("дз 7", "25.10"))})
    seen = []

    def assistant(content):
        seen.append(str(content))
        return {"text": "", "action": "none", "action_arg": "", "tool": "none", "tool_query": "", "tool_topic": "",
                "tool_from": "", "tool_to": "", "capture": "yes", "capture_topic": "summary",
                "capture_lines": "дз 7 до 25.10"}

    e.t.llm.rules = {"дз 7": {"type": "deadline", "title": "дз 7", "date": "2026-10-25"}}
    e.t.llm.responses["assistant"] = assistant
    try:
        await feed(e, _media(6, document=Document(
            file_id="x", file_unique_id="x", file_name="plan.xlsx",
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")))
        assert any("дз 7 | 25.10" in s for s in seen)
        (item,) = await e.t.items.by_source(UID, 6)
        assert item.title == "дз 7"
        assert not any(NO_MEDIA in (m.text or "") or "summary или itmo" in (m.text or "")
                       for m in e.session.sends())
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_his_help_says_what_he_may_send(db, clock, tmp_path):
    e = await _with_media(db, clock, tmp_path, {})
    lines = await MediaFeature().guest_help(e.t)
    try:
        assert len(lines) == 1 and "фото" in lines[0].lower() and "xlsx" in lines[0]
        assert not any(w in lines[0].lower() for w in ("голос", "docs", "запис"))
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_a_wide_table_is_cut_for_his_chat_and_not_kept_whole_in_the_dialog(db, clock, tmp_path):
    """60 rows × 40 cells is ~200 thousand characters — over his day's tokens in one call, and again
    with every next message from the dialog memory. The chat gets the first rows up to sheets.CHAT_CHARS, he is told
    so, and the dialog keeps one short line, not the table."""
    from planner.features.media import sheets

    rows = [[f"r{r}c{c} " + "x" * 80 for c in range(40)] for r in range(60)]
    e = await _with_media(db, clock, tmp_path, {"x": _xlsx(*rows)})
    seen = []

    def assistant(content):
        seen.append(str(content))
        return {"text": "ок", "action": "none", "action_arg": "", "tool": "none", "tool_query": "", "tool_topic": "",
                "tool_from": "", "tool_to": "", "capture": "no", "capture_topic": "", "capture_lines": ""}

    e.t.llm.responses["assistant"] = assistant
    try:
        await feed(e, _media(7, document=Document(
            file_id="x", file_unique_id="x", file_name="wide.xlsx",
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")))
        (content,) = seen
        assert "r0c0" in content and "r59c0" not in content
        assert len(content) < sheets.CHAT_CHARS + 20_000  # the table part is cut; the rest is the usual prompt
        turns = await e.t.turns.recent(UID, None, clock.now() - timedelta(hours=1), 10)
        (said,) = [text for role, text in turns if role == "user"]
        assert len(said) < 200 and "wide.xlsx" in said
        assert any("первые" in (m.text or "") for m in e.session.sends())
    finally:
        await e.t.db.close()
        await e.bot.session.close()
