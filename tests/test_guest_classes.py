"""A guest's own weekly classes: a guest from another university sends a
photo of his timetable, «Да» puts his classes into his own plan every week; /classes and /settings classes are his,
in his words. A groupmate who joined the owner's group has the group's classes: none are offered to him."""

from dataclasses import replace
from datetime import date


from planner.bot.handlers_core import guest_settings_answer
from planner.features.media import vision
from planner.features.media.files import FileRef
from planner.features.schedule import ScheduleFeature
from planner.features.schedule.service import overview
from planner.models import ItemStatus
from planner.packs import guest_features, guest_jobs
from planner.services import chat_actions, days
from tests.fakes import FakeMessenger, make_env, make_msg, prod_guest_features
from tests.test_tenants import UID, tenant_of

JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 32
CHINESE = {"title": "Китайский язык", "day": "sat", "start": "10:00", "end": "11:30"}  # made up


async def _guest(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    tg = FakeMessenger(chat_id=UID)
    tg.files["ph"] = JPEG_BYTES
    t = await tenant_of(e.ctx, tmp_path, tg=tg, features=[ScheduleFeature()])
    return t, tg


async def _timetable(t, *slots, msg_id=701):
    t.llm.responses["media_file"] = lambda content: {
        "doc_type": "расписание", "summary": "Пары", "items": [], "closes_item_id": None,
        "study": {"links": [], "classes": list(slots), "hide": [], "lab_day": None}}
    msg = replace(make_msg("", msg_id=msg_id, kind="photo", topic="summary", thread_id=None), chat_id=UID)
    await vision.handle_files(t, msg, [FileRef("ph", "photo", 50_000, "image/jpeg")], chat_role="private")


def _offer(tg):
    found = [s for s in tg.sent if s.kb and any((b.callback_data or "").startswith("ia:")
                                                 for row in s.kb.inline_keyboard for b in row)]
    return found


def test_a_guest_has_the_timetable_but_not_its_sunday_job():
    features = prod_guest_features()
    assert "schedule" in {f.name for f in features}
    assert "schedule.ask" not in {j.id for j in guest_jobs(guest_features(features))}


async def test_his_timetable_photo_puts_his_classes_into_his_plan_every_week(db, clock, tmp_path):
    t, tg = await _guest(db, clock, tmp_path)
    try:
        await _timetable(t, CHINESE)
        (sent,) = _offer(tg)
        assert "Китайский язык" in sent.text and sent.chat_id == UID
        assert await t.kv.get("classes") in (None, [])
        action = int(sent.kb.inline_keyboard[0][0].callback_data.split(":")[1])
        assert "✅" in await chat_actions.resolve(t, action, True)
        (weekly,) = [i for i in await t.items.query(statuses=[ItemStatus.ACTIVE]) if i.meta.get("rrule")]
        assert weekly.title == "Китайский язык" and weekly.meta["rrule"] == "FREQ=WEEKLY;BYDAY=SA"
        saturday = date(2026, 10, 17)
        assert any("Китайский язык" in line for line in await days.day_lines(t, saturday))
        assert "Китайский язык" in await overview(t)
    finally:
        await t.db.close()


async def test_a_groupmate_who_joined_gets_no_classes_offered(db, clock, tmp_path):
    t, tg = await _guest(db, clock, tmp_path)
    try:
        await t.kv.set("study_group", True)
        await _timetable(t, CHINESE)
        assert not _offer(tg)
    finally:
        await t.db.close()


async def test_his_settings_say_his_classes_in_his_words_and_off_drops_them(db, clock, tmp_path):
    t, tg = await _guest(db, clock, tmp_path)
    try:
        assert "classes" not in await guest_settings_answer(t, "")  # none yet: not a word about them
        await t.kv.set("classes", [{**CHINESE, "key": "file-1", "every": "week"}])
        listing = await guest_settings_answer(t, "")
        assert "Китайский язык · сб 10:00–11:30" in listing and "{" not in listing
        answer = await guest_settings_answer(t, "classes off")
        assert await t.kv.get("classes") == [] and "{" not in answer
        assert not [i for i in await t.items.query(statuses=[ItemStatus.ACTIVE]) if i.meta.get("rrule")]
    finally:
        await t.db.close()


async def test_his_help_names_classes_only_once_he_has_some(db, clock, tmp_path):
    t, tg = await _guest(db, clock, tmp_path)
    try:
        assert await ScheduleFeature().guest_help(t) == []
        await t.kv.set("classes", [{**CHINESE, "key": "file-1", "every": "week"}])
        assert await ScheduleFeature().guest_help(t) == ["/classes — расписание пар"]
    finally:
        await t.db.close()
