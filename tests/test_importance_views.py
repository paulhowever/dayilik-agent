"""Importance in views: the order of a day and the «!» mark where the plan is shown;
never in the groupmates' chat."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from planner.features.board import BoardFeature, service
from planner.features.study import pairs
from planner.features.study import deeds
from planner.models import Item, ItemStatus, ItemType
from planner.services import days
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")
HIGH, LOW = {"importance": "high"}, {"importance": "low"}


def at(day: int, hour: int = 0, month: int = 10) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=MSK)


def item(title, *, type=ItemType.TASK, topic="work", start=None, meta=None, msg_id=None) -> Item:
    return Item(type=type, title=title, topic=topic, status=ItemStatus.ACTIVE, start_at=start,
                all_day=start is not None and start.hour == 0, meta=dict(meta or {}),
                source_chat_id=-1001 if msg_id else None, source_msg_id=msg_id)


@pytest.fixture
async def env(db, clock):
    return await make_env(db, clock, features=[BoardFeature(delay=None)])


async def put(env, items):
    for i in items:
        await env.ctx.items.insert(i)


async def test_an_important_deed_without_time_stands_first_and_a_timed_event_keeps_its_place(env):
    await put(env, [
        item("созвон", type=ItemType.EVENT, start=at(16, 15), meta=HIGH),
        item("обычное", start=at(16)),
        item("не горит", start=at(16), meta=LOW),
        item("важное", start=at(16), meta=HIGH),
        item("утро", type=ItemType.EVENT, start=at(16, 9)),
    ])
    found = (await days.by_day(env.ctx, date(2026, 10, 16), 1))[date(2026, 10, 16)]
    assert [i.title for i in found] == ["важное", "обычное", "не горит", "утро", "созвон"]


def test_the_line_marks_a_high_deed_and_only_it(env):
    deadline = item("отчёт", type=ItemType.DEADLINE, start=at(16, 18), meta=HIGH)
    assert days.line(env.ctx, deadline) == "• 18:00 ⏳ ! отчёт"
    assert days.line(env.ctx, item("купить воду", start=at(16), meta=LOW)) == "• купить воду"
    assert days.line(env.ctx, item("купить воду", start=at(16))) == "• купить воду"


async def test_summary_and_itmo_show_the_mark(env):
    await put(env, [
        item("отчёт", start=at(17), meta=HIGH),
        item("анкета", meta=HIGH),
        item("лаба 3", type=ItemType.DEADLINE, topic="itmo", start=at(20), meta=HIGH),
        item("конспект", topic="itmo", meta=HIGH),
        item("эссе", type=ItemType.DEADLINE, topic="itmo", start=at(21), meta=LOW),
    ])
    summary = await service.summary_text(env.ctx)
    assert "• ! отчёт" in summary and "• ! анкета" in summary
    itmo = service.itmo_text(env.ctx, await service.study_items(env.ctx))
    assert "• ! лаба 3" in itmo and "• ! конспект" in itmo and "• эссе" in itmo


async def test_an_overflowing_post_cuts_low_deeds_before_later(env):
    long = "с очень длинным названием, чтобы набрать текст на лимит сообщения"
    await put(env, [item(f"не горит {n} {long}", start=at(17), meta=LOW) for n in range(45)])
    await put(env, [item(f"суббота {n} {long}", start=at(17)) for n in range(20)])
    await put(env, [item(f"потом {n}", start=at(1, month=12)) for n in range(5)])
    text = await service.summary_text(env.ctx)
    assert service.visible_len(text) <= service.LIMIT
    assert all(f"потом {n}" in text for n in range(5))  # «Позже» whole
    assert all(f"суббота {n} " in text for n in range(20))  # ordinary lines whole
    assert "не горит 44" not in text and "…показано" in text


async def test_personal_dd_marks_high_and_dd_important_lists_only_high(env):
    await put(env, [
        item("отчёт", type=ItemType.DEADLINE, start=at(20), meta=HIGH),
        item("налог", type=ItemType.DEADLINE, start=at(21)),
        item("анкета", meta=HIGH),
        item("разобрать загрузки", meta=LOW),
        item("починить кран"),
    ])
    text = await deeds.deeds_text(env.ctx)
    assert "! отчёт" in text and "• ! анкета" in text and "! налог" not in text
    undated = text.split("📝 <b>Без даты</b>\n")[1].split("\n\n")[0].splitlines()
    assert undated == ["• ! анкета", "• починить кран", "• разобрать загрузки"]  # important first, low last
    only = await deeds.deeds_text(env.ctx, important=True)
    assert "отчёт" in only and "анкета" in only
    assert all(t not in only for t in ("налог", "разобрать загрузки", "починить кран"))


async def test_dd_important_with_none_says_so(env):
    await put(env, [item("починить кран")])
    assert await deeds.deeds_text(env.ctx, important=True) == deeds.EMPTY_IMPORTANT


async def test_the_groupmates_dd_never_shows_the_mark(env):
    await put(env, [item("лаба 3", type=ItemType.DEADLINE, topic="itmo", start=at(20), meta=HIGH, msg_id=5),
                    item("конспект", topic="itmo", meta=HIGH, msg_id=6)])
    text = await pairs.dd_text(env.ctx)
    assert "лаба 3" in text and "конспект" in text and "!" not in text


async def test_a_guest_gets_the_same_in_his_own_base(db, clock, tmp_path):
    from planner.features.study import StudyFeature
    from tests.test_tenants import UID, dm, feed, live_pair

    study = StudyFeature()
    e = await live_pair(db, clock, tmp_path, owner_features=[study], tenant_features=[study])
    try:
        await e.t.items.insert(item("анкета", meta=HIGH))
        await e.t.items.insert(item("починить кран"))
        await e.t.items.insert(item("отчёт", start=at(16) + timedelta(days=1), meta=HIGH))
        await feed(e, dm(UID, "/dd", 1))
        await feed(e, dm(UID, "/dd важное", 2))
        await feed(e, dm(UID, "/week", 3))
        dd, important, week = (m.text for m in e.session.sends()[-3:])
        assert "• ! анкета" in dd and "• починить кран" in dd
        assert "анкета" in important and "починить кран" not in important
        assert "! отчёт" in week
    finally:
        await e.t.db.close()
        await e.bot.session.close()
