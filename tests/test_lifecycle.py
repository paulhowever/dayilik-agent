"""Start and stop: a broken feature, work in flight on shutdown, runs missed by a restart, start-up jobs."""

import asyncio
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from planner.features.base import Feature, JobSpec
from planner.features.proactive import ProactiveFeature
from planner.lifecycle import InFlight, shutdown
from planner.models import Item, ItemStatus, ItemType
from planner.scheduler import CATCH_UP_DELAY, START_DELAY
from tests.aps_clock import on_fake_time, start
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")


class Broken(Feature):
    name = "broken"

    async def on_startup(self, ctx):
        raise RuntimeError("boom")


class Closing(Feature):
    name = "closing"

    def __init__(self):
        self.closed = False

    async def on_shutdown(self, ctx):
        self.closed = True


async def test_a_feature_failing_on_startup_is_left_out_and_reported(db, clock):
    proactive = ProactiveFeature()
    env = await make_env(db, clock, features=[Broken(), proactive])
    assert env.ctx.features == [proactive]
    (note,) = env.tg.sent
    assert "broken" in note.text and note.thread_id is None  # no «бот» topic yet: General


async def test_shutdown_waits_for_work_in_flight_then_closes_features_and_the_database(db, clock):
    closing = Closing()
    env = await make_env(db, clock, features=[closing])
    finished = []

    async def handler():
        await asyncio.sleep(0.05)
        await env.ctx.kv.set("written_late", True)  # the database must still be open
        finished.append(True)

    task = asyncio.create_task(env.ctx.inflight.run(handler()))
    await asyncio.sleep(0)
    closed = []
    await shutdown(env.ctx, close_session=_mark(closed))
    assert finished and task.done() and closing.closed and closed == [True]
    assert env.ctx.db._conn is None


async def _mark(closed):
    closed.append(True)


async def test_in_flight_gives_up_after_the_grace_period():
    inflight = InFlight()
    task = asyncio.create_task(inflight.run(asyncio.sleep(5)))
    await asyncio.sleep(0)
    assert len(inflight) == 1
    assert await inflight.wait(grace=0.01) is False
    task.cancel()


async def _catch_up(env, kind):
    (job,) = [j for j in ProactiveFeature().jobs() if j.id == f"proactive.{kind}"]
    await job.after_start(env.ctx)


async def test_a_morning_missed_by_a_restart_is_sent_once(db, clock):
    env = await make_env(db, clock, features=[ProactiveFeature()], calendar=False)  # morning_time 08:30
    await env.ctx.items.insert(Item(type=ItemType.TASK, title="справка", status=ItemStatus.ACTIVE,
                                    start_at=datetime(2026, 10, 16, tzinfo=MSK), all_day=True))
    env.clock.set(datetime(2026, 10, 16, 8, 50, tzinfo=MSK))
    await _catch_up(env, "morning")
    assert len(env.tg.sent) == 1 and "справка" in env.tg.sent[0].text
    await _catch_up(env, "morning")  # already in proactive_log
    assert len(env.tg.sent) == 1


async def test_no_catch_up_long_after_the_time_or_before_it(db, clock):
    env = await make_env(db, clock, features=[ProactiveFeature()])
    await env.ctx.items.insert(Item(type=ItemType.TASK, title="справка", status=ItemStatus.ACTIVE,
                                    start_at=datetime(2026, 10, 16, tzinfo=MSK), all_day=True))
    for hh, mm in ((9, 5), (8, 20)):
        env.clock.set(datetime(2026, 10, 16, hh, mm, tzinfo=MSK))
        await _catch_up(env, "morning")
    env.clock.set(datetime(2026, 10, 16, 12, 10, tzinfo=MSK))  # the monthly time, but not the 1st
    await _catch_up(env, "monthly")
    assert env.tg.sent == [] and env.tg.photos == []


async def test_start_up_jobs_are_scheduled_a_minute_after_the_start(db, clock):
    from planner.scheduler import START_DELAY, Scheduler

    async def nothing(ctx):
        return None

    env = await make_env(db, clock)
    scheduler = Scheduler(env.ctx)
    await scheduler.start([JobSpec("x.sync", nothing, interval_seconds=3600, after_start=nothing)])
    try:
        start = scheduler.sched.get_job("x.sync:start")
        assert (start.next_run_time - env.clock.now()).total_seconds() == START_DELAY
    finally:
        scheduler.shutdown()


async def _cron_env(db, clock, now):
    env = await make_env(db, clock)
    env.clock.set(now)
    return env


async def _start(env, job):
    from planner.scheduler import Scheduler

    scheduler = Scheduler(env.ctx)
    await scheduler.start([job])
    return scheduler


def _counting():
    runs = []

    async def func(ctx):
        runs.append(ctx.clock.now())

    return runs, func


async def test_a_cron_job_missed_by_a_restart_runs_once_after_the_start(db, clock):
    from planner.scheduler import CATCH_UP_DELAY

    env = await _cron_env(db, clock, datetime(2026, 10, 16, 11, 10, tzinfo=MSK))
    await env.ctx.kv.set("state:last_run:x.daily", datetime(2026, 10, 15, 11, 0, tzinfo=MSK).isoformat())
    runs, func = _counting()
    scheduler = await _start(env, JobSpec("x.daily", func, schedule="11:00"))
    try:
        catch = scheduler.sched.get_job("x.daily:catch_up")
        assert catch is not None
        assert (catch.next_run_time - env.clock.now()).total_seconds() == CATCH_UP_DELAY
        await catch.func()
        assert len(runs) == 1
        assert await env.ctx.kv.get("state:last_run:x.daily") == env.clock.now().isoformat()
    finally:
        scheduler.shutdown()


async def test_the_deadlines_after_a_double_catch_up_leave_out_what_the_morning_listed(db, clock, monkeypatch):
    # Both runs lost to a restart at 9:10 (morning 9:00, deadlines 9:01). The morning's own catch-up writes
    # proactive_log before the deadlines' general catch-up reads it, or the deadlines repeat what the morning
    # listed. Real scheduler on the fake clock: the order is the one the owner gets after a deploy.
    on_fake_time(monkeypatch, clock)
    env = await make_env(db, clock, features=[ProactiveFeature()], calendar=False)
    env.clock.set(datetime(2026, 10, 16, 9, 10, tzinfo=MSK))
    await env.ctx.kv.set("morning_time", "09:00")
    await env.ctx.kv.set("deadlines_time", "09:01")
    await env.ctx.kv.set("state:last_run:proactive.deadlines", "2026-10-15T09:01:00+03:00")
    for title, due in (("дз по матану", date(2026, 10, 17)), ("диплом", date(2026, 10, 23))):  # tomorrow, in a week
        await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title=title, status=ItemStatus.ACTIVE,
                                        start_at=datetime.combine(due, time(), MSK), all_day=True))
    driven = await start(env.ctx, ProactiveFeature().jobs())
    try:
        assert "proactive.deadlines:catch_up" in driven.jobs()
        await driven.advance(START_DELAY)  # the morning's own catch-up
        assert len(env.tg.sent) == 1, "the deadlines' catch-up must wait for the morning's"
        assert "дз по матану" in env.tg.sent[0].text
        await driven.advance(CATCH_UP_DELAY - START_DELAY)  # then the deadlines'
        assert len(env.tg.sent) == 2
        deadlines = env.tg.sent[1].text
        assert "диплом" in deadlines  # what the morning does not list still comes
        assert "дз по матану" not in deadlines  # and what it listed is not said twice
    finally:
        await driven.close()


async def test_no_general_catch_up_when_it_ran_long_ago_never_ran_or_has_its_own(db, clock):
    runs, func = _counting()
    cases = [
        (datetime(2026, 10, 16, 11, 40, tzinfo=MSK), "2026-10-15T11:00:00+03:00", None),  # 40 min late
        (datetime(2026, 10, 16, 10, 50, tzinfo=MSK), "2026-10-15T11:00:00+03:00", None),  # not yet today
        (datetime(2026, 10, 16, 11, 10, tzinfo=MSK), "2026-10-16T11:00:01+03:00", None),  # already ran
        (datetime(2026, 10, 16, 11, 10, tzinfo=MSK), None, None),  # unknown: the first start with this code
        (datetime(2026, 10, 16, 11, 10, tzinfo=MSK), "2026-10-15T11:00:00+03:00", func),  # catches up itself
    ]
    for now, last, after in cases:
        env = await _cron_env(db, clock, now)
        await env.ctx.kv.set("state:last_run:x.daily", last)
        scheduler = await _start(env, JobSpec("x.daily", func, schedule="11:00", after_start=after))
        try:
            assert scheduler.sched.get_job("x.daily:catch_up") is None, (now, last, after)
        finally:
            scheduler.shutdown()


async def test_a_cron_run_is_recorded_and_an_interval_run_is_not(db, clock):
    env = await _cron_env(db, clock, datetime(2026, 10, 16, 9, 0, tzinfo=MSK))
    runs, func = _counting()
    scheduler = await _start(env, JobSpec("x.daily", func, schedule="11:00"))
    try:
        await scheduler.sched.get_job("x.daily").func()
        assert await env.ctx.kv.get("state:last_run:x.daily") == env.clock.now().isoformat()
    finally:
        scheduler.shutdown()
    scheduler = await _start(env, JobSpec("x.often", func, interval_seconds=60))
    try:
        await scheduler.sched.get_job("x.often").func()
        assert await env.ctx.kv.get("state:last_run:x.often") is None
    finally:
        scheduler.shutdown()
