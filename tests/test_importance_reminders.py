"""Importance in reminders: a high deadline is reminded at
14, 7, 3, 2, 1 and 0 days, a low one only the day before and on the day, all inside the 10:05 run; «Главное» opens
the morning (three lines, then «и ещё N»); the evening checks a high deed first; the calendar gets PRIORITY."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from planner.cal.ical import build_ics
from planner.features.proactive import ProactiveFeature
from planner.features.proactive.deadlines import due_deadlines, run_deadlines
from planner.features.proactive.evening import build_check
from planner.features.proactive.morning import build_morning
from planner.models import Item, ItemStatus, ItemType
from tests.fakes import CHAT, make_env

MSK = ZoneInfo("Europe/Moscow")
FRI = date(2026, 10, 16)
HIGH, LOW = {"importance": "high"}, {"importance": "low"}


def at(day: date, hh: int = 0, mm: int = 0) -> datetime:
    return datetime.combine(day, time(hh, mm), tzinfo=MSK)


async def put(ctx, title, day, *, type=ItemType.DEADLINE, meta=None, hour=None) -> Item:
    return await ctx.items.insert(Item(type=type, title=title, topic="summary", status=ItemStatus.ACTIVE,
                                       start_at=at(day, hour or 0), all_day=hour is None, meta=dict(meta or {})))


@pytest.fixture
async def env(db, clock):
    e = await make_env(db, clock, features=[ProactiveFeature()], calendar=False)
    e.clock.set(at(FRI, 10, 5))
    return e


async def _due(ctx, today=FRI) -> dict[str, int]:
    return {i.title: left for i, left in await due_deadlines(ctx, today)}


# --- deadlines at 10:05 ---------------------------------------------------------------------------

async def test_a_high_deadline_fourteen_days_away_is_in_the_run_and_an_ordinary_one_is_not(env):
    await put(env.ctx, "анкета в банк", FRI + timedelta(days=14), meta=HIGH)
    await put(env.ctx, "купить батарейки", FRI + timedelta(days=14))
    assert await _due(env.ctx) == {"анкета в банк": 14}
    msg_id = await run_deadlines(env.ctx)  # the 10:05 run of a day without a morning
    text = env.tg.messages[msg_id].text
    assert "! анкета в банк" in text and "батарейки" not in text


@pytest.mark.parametrize("left", [14, 7, 3, 2, 1, 0])
async def test_a_high_deadline_is_reminded_on_each_of_its_days(env, left):
    await put(env.ctx, "анкета", FRI + timedelta(days=left), meta=HIGH)
    assert await _due(env.ctx) == {"анкета": left}


@pytest.mark.parametrize("left", [13, 5, 4])
async def test_a_high_deadline_is_quiet_between_its_days(env, left):
    await put(env.ctx, "анкета", FRI + timedelta(days=left), meta=HIGH)
    assert await _due(env.ctx) == {}


@pytest.mark.parametrize(("left", "reminded"), [(14, False), (7, False), (3, False), (1, True), (0, True)])
async def test_a_low_deadline_only_the_day_before_and_on_the_day(env, left, reminded):
    await put(env.ctx, "разобрать загрузки", FRI + timedelta(days=left), meta=LOW)
    assert ("разобрать загрузки" in await _due(env.ctx)) is reminded


async def test_a_low_deadline_stays_quiet_even_when_a_rule_would_remind(env):
    async def always(_ctx, _item, _due, _today):
        return True
    env.ctx.reminder_rules.append(always)
    await put(env.ctx, "разобрать загрузки", FRI + timedelta(days=3), meta=LOW)
    assert await _due(env.ctx) == {}


async def test_a_high_event_gets_no_deadline_ping(env):
    for left in (14, 7, 1, 0):
        await put(env.ctx, f"созвон {left}", FRI + timedelta(days=left), type=ItemType.EVENT, meta=HIGH, hour=15)
    assert await _due(env.ctx) == {}
    assert await run_deadlines(env.ctx) is None


async def test_an_occurrence_of_a_high_series_is_marked(env):
    await put(env.ctx, "оплата интернета", date(2026, 9, 30), meta={**HIGH, "rrule": "FREQ=MONTHLY;BYMONTHDAY=30"})
    assert await _due(env.ctx) == {"оплата интернета": 14}
    msg_id = await run_deadlines(env.ctx)
    assert "<b>! оплата интернета</b> — пт, 30 окт, через 14 дн." in env.tg.messages[msg_id].text


async def test_many_high_deadlines_are_one_message_within_the_limit(env):
    await env.ctx.kv.set("push_limit", 1)
    for left in (14, 7, 3, 2):
        await put(env.ctx, f"важное {left}", FRI + timedelta(days=left), meta=HIGH)
    assert await run_deadlines(env.ctx)
    assert len(env.tg.sent) == 1 and env.tg.sent[0].chat_id == CHAT  # his chat, never the groupmates'
    assert await env.ctx.notifier.send("other", "ещё одно") is None  # the limit is spent, not exceeded


async def test_high_deadlines_wait_out_quiet_hours(env):
    sat = FRI + timedelta(days=1)
    await put(env.ctx, "анкета", sat + timedelta(days=14), meta=HIGH)
    env.clock.set(at(sat, 0, 30))
    assert await run_deadlines(env.ctx) is None
    assert env.tg.sent == []


# --- the morning ------------------------------------------------------------------------------------

async def test_the_morning_opens_with_three_important_lines_and_the_rest_counted(env):
    await put(env.ctx, "старый отчёт", FRI - timedelta(days=2), type=ItemType.TASK, meta=HIGH)  # overdue
    await put(env.ctx, "звонок в банк", FRI, type=ItemType.TASK, meta=HIGH)
    await put(env.ctx, "анкета", FRI + timedelta(days=4), meta=HIGH)
    await put(env.ctx, "курсач", FRI + timedelta(days=9), meta=HIGH)
    await put(env.ctx, "виза", FRI + timedelta(days=12), meta=HIGH)
    await put(env.ctx, "батарейки", FRI + timedelta(days=3))
    text = await build_morning(env.ctx, FRI)
    head, _, rest = text.partition("\n\n")[2].partition("\n\n")
    lines = head.splitlines()
    assert lines[0] == "<b>Главное</b>"
    assert [ln.split(" — ")[0] for ln in lines[1:4]] == ["• ! старый отчёт", "• ! звонок в банк", "• ! анкета"]
    assert lines[4] == "и ещё 2 важных → /dd важное"
    assert "просрочен на 2 дн." in lines[1]
    assert "старый отчёт" not in rest and "звонок в банк" not in rest  # not twice
    assert "батарейки" in rest


async def test_no_important_deeds_no_block(env):
    await put(env.ctx, "батарейки", FRI + timedelta(days=1))
    assert "Главное" not in await build_morning(env.ctx, FRI)


async def test_an_important_deed_without_a_date_is_not_in_the_morning(env):
    await env.ctx.items.insert(Item(type=ItemType.TASK, title="позвонить бабушке", topic="summary",
                                    status=ItemStatus.ACTIVE, meta=dict(HIGH)))
    assert "бабушке" not in (await build_morning(env.ctx, FRI) or "")


# --- the evening ------------------------------------------------------------------------------------

async def test_the_evening_checks_a_high_deed_first_and_a_low_one_last(env):
    await put(env.ctx, "не горит", FRI, type=ItemType.TASK, meta=LOW)
    await put(env.ctx, "обычное", FRI, type=ItemType.TASK)
    await put(env.ctx, "важное", FRI, type=ItemType.TASK, meta=HIGH)
    prompt = await build_check(env.ctx, FRI)
    assert [o.line for o in prompt.offers] == ["! важное", "обычное", "не горит"]


# --- the calendar -----------------------------------------------------------------------------------

@pytest.mark.parametrize(("meta", "priority"), [(HIGH, "PRIORITY:1"), (LOW, "PRIORITY:9"), ({}, None)])
def test_the_calendar_gets_the_priority(meta, priority):
    item = Item(type=ItemType.DEADLINE, title="отчёт", topic="summary", status=ItemStatus.ACTIVE,
                start_at=at(FRI), all_day=True, meta=dict(meta))
    ics = build_ics(item, description="", now=at(FRI))
    assert (priority in ics) if priority else ("PRIORITY" not in ics)


# --- a guest ----------------------------------------------------------------------------------------

async def test_a_guest_gets_the_same_in_his_own_base(db, clock, tmp_path):
    from tests.test_tenants import live_pair

    clock.set(at(FRI, 10, 5))
    e = await live_pair(db, clock, tmp_path, owner_features=[ProactiveFeature()],
                        tenant_features=[ProactiveFeature()])
    try:
        await put(e.t, "его анкета", FRI + timedelta(days=14), meta=HIGH)
        await put(e.t, "его загрузки", FRI + timedelta(days=3), meta=LOW)
        assert await _due(e.t) == {"его анкета": 14}
        assert "! его анкета" in await build_morning(e.t, FRI)
        assert await _due(e.ctx) == {}  # the owner's base has none of it
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_a_high_deadline_the_morning_named_is_not_pinged_again_at_10_05(env):
    await put(env.ctx, "курсач", FRI + timedelta(days=7), meta=HIGH)
    assert "! курсач" in await build_morning(env.ctx, FRI)
    assert await run_deadlines(env.ctx, skip_morning=True) is None  # one mention that morning, not two
    assert "курсач" in env.tg.messages[await run_deadlines(env.ctx)].text  # without a morning: the ping stays


async def test_a_high_deadline_counted_in_the_rest_is_still_pinged(env):
    for n in range(3):
        await put(env.ctx, f"просрочено {n}", FRI - timedelta(days=1 + n), type=ItemType.TASK, meta=HIGH)
    await put(env.ctx, "курсач", FRI + timedelta(days=7), meta=HIGH)
    assert "курсач" not in await build_morning(env.ctx, FRI)
    assert "курсач" in env.tg.messages[await run_deadlines(env.ctx, skip_morning=True)].text


@pytest.mark.parametrize("junk", [["high"], {"a": 1}, 5])
def test_a_broken_level_in_meta_gives_no_priority_and_no_error(junk):
    item = Item(type=ItemType.DEADLINE, title="отчёт", topic="summary", status=ItemStatus.ACTIVE,
                start_at=at(FRI), all_day=True, meta={"importance": junk})
    assert "PRIORITY" not in build_ics(item, description="", now=at(FRI))
