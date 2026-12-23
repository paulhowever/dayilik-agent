"""services/days: the items of each day, one renderer for /week and the summary post."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType
from planner.services import days
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")


@pytest.fixture
async def env(db, clock):
    return await make_env(db, clock, features=[])


def at(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, tzinfo=MSK)


async def test_by_day_spreads_items_and_routines_over_the_days_all_day_first(env):
    for i in [
        Item(type=ItemType.EVENT, title="созвон", topic="work", status=ItemStatus.ACTIVE, start_at=at(16, 15)),
        Item(type=ItemType.TASK, title="купить воду", topic="summary", status=ItemStatus.ACTIVE, start_at=at(16),
             all_day=True),
        Item(type=ItemType.EVENT, title="пробежка", topic="gym", status=ItemStatus.ACTIVE, start_at=at(12, 8),
             meta={"rrule": "FREQ=WEEKLY;BYDAY=SA"}),
        Item(type=ItemType.EVENT, title="Арсенал — Спартак", topic="sport", status=ItemStatus.ACTIVE,
             start_at=at(18, 19)),
        Item(type=ItemType.TASK, title="далеко", topic="work", status=ItemStatus.ACTIVE, start_at=at(25)),
    ]:
        await env.ctx.items.insert(i)
    found = await days.by_day(env.ctx, date(2026, 10, 16), 3)
    assert list(found) == [date(2026, 10, 16), date(2026, 10, 17), date(2026, 10, 18)]
    assert [i.title for i in found[date(2026, 10, 16)]] == ["купить воду", "созвон"]
    assert [i.title for i in found[date(2026, 10, 17)]] == ["пробежка"]
    assert [i.title for i in found[date(2026, 10, 18)]] == ["Арсенал — Спартак"]  # the caller decides on matches


def test_line_takes_a_title_of_the_caller(env):
    item = Item(type=ItemType.DEADLINE, title="отчёт <x>", topic="work", status=ItemStatus.ACTIVE,
                start_at=at(16, 18))
    assert days.line(env.ctx, item) == "• 18:00 ⏳ отчёт &lt;x&gt;"
    assert days.line(env.ctx, item, '<a href="u">отчёт</a>') == '• 18:00 ⏳ <a href="u">отчёт</a>'


async def test_an_own_event_is_never_lost_to_a_twin_match(env):
    for i in [
        Item(type=ItemType.EVENT, title="Арсенал — Спартак", topic="summary", status=ItemStatus.ACTIVE,
             start_at=at(18), all_day=True, source_chat_id=-1001, source_msg_id=5),
        Item(type=ItemType.EVENT, title="Арсенал — Спартак", topic="sport", status=ItemStatus.ACTIVE,
             start_at=at(18, 19)),
    ]:
        await env.ctx.items.insert(i)
    found = (await days.by_day(env.ctx, date(2026, 10, 18), 1))[date(2026, 10, 18)]
    assert sorted(i.topic for i in found) == ["sport", "summary"]
    assert await days.day_lines(env.ctx, date(2026, 10, 18)) == ["• Арсенал — Спартак"]
