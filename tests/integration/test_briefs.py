"""The morning brief and the deadline reminders as the scheduler runs them, at the owner's hours, on the
prod wiring. A deed without a date or deadline is never in them (the owner's rule): only in /dd, on the board and
in answers to a direct question."""

import pytest
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from planner.features.proactive import ProactiveFeature
from planner.models import Item, ItemType
from planner.scheduler import CORE_JOBS, Scheduler
from tests.integration.harness import BOT_THREAD, PLAN_THREADS, has_card

MSK = ZoneInfo("Europe/Moscow")
UNDATED = ("починить велик", "диплом когда-нибудь")


async def add(live, title, day=None, *, type=ItemType.TASK, hour=None, topic="summary"):
    start = datetime.combine(day, time(hour or 0), tzinfo=MSK) if day else None
    draft = Item(type=type, title=title, topic=topic, start_at=start, all_day=day is not None and hour is None)
    (item,) = await live.ctx.actions.propose([draft])
    return await live.ctx.actions.accept(item.id)


async def at_fire_time(live, sched: Scheduler, job_id: str) -> None:
    """Moves the clock to the job's next fire time and runs it the way APScheduler would."""
    job = next(j for j in sched.jobs if j.id == job_id)
    fire = (await sched._trigger(job)).get_next_fire_time(None, live.clock.now())
    live.clock.set(fire)
    await sched._runner(job)()


@pytest.mark.nonprod(feed=False)
async def test_the_morning_and_the_deadlines_at_his_hours_without_undated_deeds(make_live):
    feature = ProactiveFeature()
    live = await make_live(features=[feature])
    await live.ctx.kv.set("morning_time", "08:30")
    await live.ctx.kv.set("deadlines_time", "08:35")
    live.clock.set(datetime(2026, 10, 15, 20, 0, tzinfo=MSK))  # Thursday evening: the next morning is Friday's
    fri = date(2026, 10, 16)
    await add(live, "созвон", fri, type=ItemType.EVENT, hour=15)
    await add(live, "лаба 3 вычгем", fri + timedelta(days=1), type=ItemType.DEADLINE)
    await add(live, "курсач", fri + timedelta(days=7), type=ItemType.DEADLINE)  # past the morning's 3 days
    await add(live, UNDATED[0])
    await add(live, UNDATED[1], type=ItemType.DEADLINE)
    sched = Scheduler(live.ctx)
    sched.jobs = [*feature.jobs(), *CORE_JOBS]

    await at_fire_time(live, sched, "proactive.morning")
    assert live.clock.now() == datetime(2026, 10, 16, 8, 30, tzinfo=MSK)
    (brief,) = [m for m in live.api.sends() if type(m).__name__ == "SendMessage"]
    assert brief.text.startswith("☀️") and "созвон" in brief.text and "лаба 3 вычгем" in brief.text
    assert "курсач" not in brief.text
    assert brief.message_thread_id == BOT_THREAD

    mark = live.api.mark()
    await at_fire_time(live, sched, "proactive.deadlines")
    assert live.clock.now() == datetime(2026, 10, 16, 8, 35, tzinfo=MSK)
    (reminder,) = live.api.texts(since=mark)
    assert "курсач" in reminder and "лаба 3 вычгем" not in reminder  # what the morning listed is left out

    everything = "\n".join(live.api.texts())
    assert not any(title in everything for title in UNDATED)
    assert live.api.in_threads(PLAN_THREADS) == [] and not has_card(live.api)
    assert [line for line in everything.splitlines() if line.startswith("⚠️")] == []  # no job failed


async def test_a_quiet_morning_sends_nothing_when_only_undated_deeds_are_open(make_live):
    feature = ProactiveFeature()
    live = await make_live(features=[feature])
    await live.ctx.kv.set("morning_time", "08:30")
    live.clock.set(datetime(2026, 10, 15, 20, 0, tzinfo=MSK))
    await add(live, UNDATED[0])
    await add(live, UNDATED[1], type=ItemType.DEADLINE)
    sched = Scheduler(live.ctx)
    sched.jobs = feature.jobs()
    await at_fire_time(live, sched, "proactive.morning")
    await at_fire_time(live, sched, "proactive.deadlines")
    assert live.api.sends() == []
