"""A guest's /day with a day after it («/day в пн», «/day завтра», «/day 20.10»): that day, read by code (the day
words planner/text/dates reads); any other word gets one line saying what /day takes; /day alone is today and
tomorrow as before (services/days). Through the production dispatcher."""

from datetime import datetime, time

from planner.features import load_features
from planner.models import Item, ItemStatus, ItemType
from planner.services.days import DAY, days_text
from tests.integration.test_guest_edges import UID, admit, answer, guest_live
from tests.test_study import FRI, MSK

HINT = "/day — сегодня и завтра; один день — /day пт, /day завтра или /day 20.10; неделя — /week."


async def his(guest, title: str, day, hour: int | None = None) -> None:
    start = datetime.combine(day, time(hour or 0), tzinfo=MSK)
    await guest.items.insert(Item(type=ItemType.TASK, title=title, topic="summary", status=ItemStatus.ACTIVE,
                                  start_at=start, all_day=hour is None))


async def test_his_day_with_a_day_shows_that_day(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    assert live.clock.today() == FRI
    mon = FRI.replace(day=FRI.day + 3)
    await his(guest, "стоматолог", mon, 15)
    await his(guest, "купить хлеб", FRI.replace(day=FRI.day + 1))
    await his(guest, "отчёт", FRI)

    monday = await answer(live, UID, "/day в пн")
    assert monday == "🗓 <b>пн, 19 окт</b>\n• 15:00 стоматолог"
    assert await answer(live, UID, "/day понедельник") == monday
    assert await answer(live, UID, "/day 19.10") == monday
    assert await answer(live, UID, "/day завтра") == "🗓 <b>Завтра</b> · сб, 17 окт\n• купить хлеб"
    assert await answer(live, UID, "/day сегодня") == "🗓 <b>Сегодня</b> · пт, 16 окт\n• отчёт"
    assert await answer(live, UID, "/day во вт") == "🗓 <b>вт, 20 окт</b>\nпусто"

    for wrong in ("/day неделя", "/day стоматолог", "/day 45.13", "/day 31.02"):
        assert await answer(live, UID, wrong) == HINT, wrong

    both = await answer(live, UID, "/day")
    assert both == await days_text(guest, DAY) and "отчёт" in both and "купить хлеб" in both
