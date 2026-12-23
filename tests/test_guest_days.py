"""A guest's own day and week: his items by code, the group's study only
after he joined it."""

from datetime import datetime, time

from planner.features.board import service as board
from planner.features.study.snapshot import refresh
from planner.features.study import StudyFeature
from planner.models import Item, ItemStatus, ItemType
from tests.fakes import StudyHost, prod_guest_features
from tests.test_access import full_help
from tests.test_study import FRI, MSK, lesson
from tests.test_tenants import UID, MARK, dm, feed, live_pair


async def _his(ctx, title, day, hour=None, kind=ItemType.TASK):
    start = datetime.combine(day, time(hour or 0), tzinfo=MSK)
    await ctx.items.insert(Item(type=kind, title=title, topic="summary", status=ItemStatus.ACTIVE, start_at=start,
                                all_day=hour is None))


async def test_his_day_and_week_show_his_own_items_and_no_group_study_until_he_joins(db, clock, tmp_path):
    from datetime import timedelta

    study = StudyFeature()
    e = await live_pair(db, clock, tmp_path, owner_features=[StudyHost(), study], tenant_features=[study])
    try:
        await lesson(e.ctx, "статистика")
        await e.ctx.items.insert(Item(type=ItemType.TASK, title=MARK, topic="me", status=ItemStatus.ACTIVE,
                                      start_at=datetime.combine(FRI, time(12), tzinfo=MSK)))
        await refresh(e.ctx)
        await _his(e.t, "стоматолог", FRI, 15)
        await _his(e.t, "купить подарок маме", FRI + timedelta(days=1))
        await _his(e.t, "отчёт по работе", FRI + timedelta(days=5), kind=ItemType.DEADLINE)
        await feed(e, dm(UID, "/day", 1))
        await feed(e, dm(UID, "/week", 2))
        day, week = (m.text for m in e.session.sends()[-2:])
        assert "15:00 стоматолог" in day and "купить подарок маме" in day and "отчёт" not in day
        assert "стоматолог" in week and "отчёт по работе" in week and "только у владельца" not in week
        assert all("статистика" not in t and MARK not in t for t in (day, week))
        await e.t.kv.set("study_group", True)
        await feed(e, dm(UID, "/day", 3))
        assert "статистика" in e.session.sends()[-1].text and "стоматолог" in e.session.sends()[-1].text
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_the_plan_window_of_a_guest_has_the_groups_classes(db, clock, tmp_path):
    study = StudyFeature()
    e = await live_pair(db, clock, tmp_path, owner_features=[StudyHost(), study], tenant_features=[study])
    try:
        await lesson(e.ctx, "статистика")
        await refresh(e.ctx)
        await _his(e.t, "стоматолог", FRI, 15)
        assert "статистика" not in await board.summary_text(e.t, window=3)
        await e.t.kv.set("study_group", True)
        text = await board.summary_text(e.t, window=3)
        assert "статистика" in text and "стоматолог" in text and "сегодня 2, завтра 0" in text
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_an_empty_day_says_so(db, clock, tmp_path):
    e = await live_pair(db, clock, tmp_path, owner_features=[], tenant_features=prod_guest_features())
    try:
        await feed(e, dm(UID, "/day", 1))
        assert "пусто" in e.session.sends()[-1].text
    finally:
        await e.t.db.close()
        await e.bot.session.close()


# --- his texts fit him: no «бот» topic, no owner tools, study words only after he joined ---

async def test_his_help_has_his_commands_and_study_lines_only_after_he_joined(db, clock, tmp_path):
    study = StudyFeature()
    e = await live_pair(db, clock, tmp_path, owner_features=[StudyHost(), study], tenant_features=[study])
    try:
        await refresh(e.ctx)
        text = await full_help(e, UID)
        for word in ("/whoami", "/glossary", "/topic", "«бот»", "/pairs", "/hide", "итмо", "стат"):
            assert word not in text.lower(), word
        assert "/day" in text and "/week" in text and "/study" in text
        await e.t.kv.set("study_group", True)
        assert "/pairs" in await full_help(e, UID)
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_his_empty_memory_and_first_answer_hint_name_no_topic_or_classes(db, clock, tmp_path):
    from planner.services import hints

    e = await live_pair(db, clock, tmp_path, owner_features=[], tenant_features=prod_guest_features())
    try:
        await feed(e, dm(UID, "/memory", 1))
        assert "«бот»" not in e.session.sends()[-1].text
        assert "пар" not in hints.FIRST_ANSWER
    finally:
        await e.t.db.close()
        await e.bot.session.close()


# --- his own minimal /settings: the morning's time and the quiet hours, nothing of the owner's ---

async def test_his_settings_change_his_morning_and_quiet_hours_only(db, clock, tmp_path):
    e = await live_pair(db, clock, tmp_path, owner_features=[], tenant_features=prod_guest_features())
    try:
        await feed(e, dm(UID, "/settings", 1))
        listing = e.session.sends()[-1].text
        assert "morning_time" in listing and "quiet_hours" in listing and "только у владельца" not in listing
        assert "asks_capture" not in listing and "quiet_topics" not in listing
        await feed(e, dm(UID, "/settings morning_time 08:30", 2))
        await feed(e, dm(UID, "/settings quiet_hours 00:00-09:00", 3))
        assert await e.t.kv.get("morning_time") == "08:30" and await e.t.kv.get("quiet_hours") == "00:00-09:00"
        assert await e.ctx.kv.get("morning_time") == "10:00"
        mood = await e.t.kv.get("ask_mood")
        await feed(e, dm(UID, "/settings ask_mood on", 4))
        assert "morning_time" in e.session.sends()[-1].text and await e.t.kv.get("ask_mood") == mood
        await feed(e, dm(UID, "/settings morning_time 25:99", 5))
        assert "Не сохранил" in e.session.sends()[-1].text
        assert "/settings" in await full_help(e, UID)
    finally:
        await e.t.db.close()
        await e.bot.session.close()
