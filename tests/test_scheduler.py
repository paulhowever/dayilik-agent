"""The real APScheduler on the fake clock (tests/aps_clock.py): a job fires by itself, a run missed by a restart is
caught up once and the regular fire does not double it, a bad schedule falls back to the default, a changed setting
moves the job live, a slow job does not overlap itself. Every deploy is a restart, so this is a path the bot takes
often; the rest of the suite calls `.func()` and compares `next_run_time`."""

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from planner.features.base import JobSpec
from planner.scheduler import CATCH_UP_DELAY, START_DELAY
from tests.aps_clock import on_fake_time, start
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")
DAY = 24 * 3600


def at(hh, mm, ss=0, day=16):
    return datetime(2026, 10, day, hh, mm, ss, tzinfo=MSK)


@pytest.fixture
async def drive(db, clock, monkeypatch):
    """drive(now, *jobs, last_run={job_id: iso}) -> (env, driven); every scheduler it started is shut down."""
    on_fake_time(monkeypatch, clock)
    started = []

    async def go(now, *jobs, last_run=None, settings=None, env=None):
        env = env or await make_env(db, clock)
        env.clock.set(now)
        for key, value in (settings or {}).items():
            await env.ctx.kv.set(key, value)
        for job_id, when in (last_run or {}).items():
            await env.ctx.kv.set(f"state:last_run:{job_id}", when)
        driven = await start(env.ctx, list(jobs))
        started.append(driven)
        return env, driven

    yield go
    for driven in started:
        await driven.close()


def counting():
    runs: list[datetime] = []

    async def func(ctx):
        runs.append(ctx.clock.now())

    return runs, func


async def test_a_daily_job_fires_by_itself_at_its_time_and_again_the_next_day(drive):
    runs, func = counting()
    env, driven = await drive(at(10, 59, 30), JobSpec("x.daily", func, schedule="11:00"))
    await driven.advance(20)
    assert runs == []
    await driven.advance(20)  # 11:00:10: the scheduler woke up on its own after 11:00:00
    assert runs == [at(11, 0, 10)]
    await driven.advance(3600)
    assert len(runs) == 1
    await driven.advance(DAY - 3600)  # tomorrow 11:00:10
    assert len(runs) == 2 and runs[1].date() == at(11, 0, day=17).date()


async def test_an_interval_job_ticks_every_period_and_is_never_recorded(drive):
    runs, func = counting()
    env, driven = await drive(at(12, 0), JobSpec("x.often", func, interval_seconds=60))
    await driven.advance(59)
    assert runs == []
    for _ in range(3):
        await driven.advance(60)
    assert len(runs) == 3
    assert await env.ctx.kv.get("state:last_run:x.often") is None


async def test_a_cron_run_is_recorded_when_it_starts(drive):
    runs, func = counting()
    env, driven = await drive(at(10, 59, 50), JobSpec("x.daily", func, schedule="11:00"))
    await driven.advance(20)
    assert await env.ctx.kv.get("state:last_run:x.daily") == at(11, 0, 10).isoformat()


async def test_a_job_missed_by_a_restart_is_caught_up_once_and_the_regular_fire_does_not_double_it(drive):
    # Deployed at 11:10 with the 11:00 run lost to the previous process: one run a few minutes after the start,
    # none from the regular schedule until tomorrow's 11:00.
    runs, func = counting()
    job = JobSpec("x.daily", func, schedule="11:00")
    env, driven = await drive(at(11, 10), job, last_run={"x.daily": at(11, 0, day=15).isoformat()})
    assert "x.daily:catch_up" in driven.jobs()
    await driven.advance(CATCH_UP_DELAY - 1)
    assert runs == []
    await driven.advance(1)
    assert runs == [at(11, 13)]
    await driven.advance(3 * 3600)  # nothing else today
    assert len(runs) == 1
    await driven.advance_to(at(11, 0, 10, day=17))
    assert len(runs) == 2 and runs[1] == at(11, 0, 10, day=17)


async def test_a_second_restart_after_the_catch_up_finds_nothing_to_catch_up(drive):
    runs, func = counting()
    job = JobSpec("x.daily", func, schedule="11:00")
    env, driven = await drive(at(11, 10), job, last_run={"x.daily": at(11, 0, day=15).isoformat()})
    await driven.advance(CATCH_UP_DELAY)
    assert len(runs) == 1
    await driven.close()
    env, again = await drive(at(11, 20), job, env=env)  # the next deploy, ten minutes later
    assert "x.daily:catch_up" not in again.jobs()
    await again.advance(3600)
    assert len(runs) == 1


async def test_a_restart_just_before_the_time_runs_the_regular_fire_once_and_the_next_restart_catches_nothing(drive):
    runs, func = counting()
    job = JobSpec("x.daily", func, schedule="11:00")
    env, driven = await drive(at(10, 59, 50), job, last_run={"x.daily": at(11, 0, day=15).isoformat()})
    assert "x.daily:catch_up" not in driven.jobs()  # 11:00 is still ahead: the regular fire handles it
    await driven.advance(20)
    assert len(runs) == 1
    await driven.close()
    env, again = await drive(at(11, 0, 30), job, env=env)  # restarted half a minute after the run it recorded
    assert "x.daily:catch_up" not in again.jobs()
    await again.advance(3600)
    assert len(runs) == 1


async def test_a_job_with_a_start_up_run_runs_it_once_a_minute_after_the_start(drive):
    runs, func = counting()
    starts, on_start = counting()
    job = JobSpec("x.sync", func, interval_seconds=3600, after_start=on_start)
    env, driven = await drive(at(12, 0), job)
    await driven.advance(START_DELAY - 1)
    assert starts == []
    await driven.advance(1)
    assert starts == [at(12, 1)]
    for _ in range(2):
        await driven.advance(3600)
    assert len(starts) == 1 and len(runs) == 2  # the hourly ticks go on, the start-up run does not repeat


@pytest.mark.parametrize("bad", ["25:99", "abc", "11", "funday 11:00", "mon 11:00 extra", "11:00:00:00", 11])
async def test_a_bad_schedule_string_falls_back_to_the_default_instead_of_a_crash_loop(drive, bad):
    # morning_time defaults to 10:00; a typo in the base must not stop the bot from starting every five minutes
    runs, func = counting()
    job = JobSpec("x.morning", func, schedule_setting="morning_time")
    env, driven = await drive(at(9, 59, 30), job, settings={"morning_time": bad})
    await driven.advance(40)
    assert runs == [at(10, 0, 10)]


async def test_a_bad_value_of_a_setting_without_a_default_falls_back_to_the_jobs_own_schedule(drive):
    runs, func = counting()
    job = JobSpec("x.own", func, schedule="07:00", schedule_setting="x_own_time")
    env, driven = await drive(at(6, 59, 30), job, settings={"x_own_time": "soon"})
    await driven.advance(40)
    assert runs == [at(7, 0, 10)]


async def test_changing_the_time_setting_moves_the_job_without_a_restart(drive):
    runs, func = counting()
    job = JobSpec("x.morning", func, schedule_setting="morning_time")
    env, driven = await drive(at(10, 59, 30), job, settings={"morning_time": "11:00"})
    await env.ctx.kv.set("morning_time", "12:00")  # /settings morning_time 12:00
    await driven.scheduler.reschedule()
    await driven.advance(40)  # 11:00:10: the old time passes in silence
    assert runs == []
    await driven.advance(3600)  # 12:00:10
    assert runs == [at(12, 0, 10)]


async def test_a_value_reschedule_cannot_read_keeps_the_old_trigger(drive):
    # No default anywhere for this setting: the bad value changes nothing instead of killing the job or the caller.
    runs, func = counting()
    job = JobSpec("x.custom", func, schedule_setting="x_custom_time")
    env, driven = await drive(at(10, 59, 30), job, settings={"x_custom_time": "11:00"})
    await env.ctx.kv.set("x_custom_time", "whenever")
    await driven.scheduler.reschedule()
    await driven.advance(40)
    assert runs == [at(11, 0, 10)]


async def test_reschedule_leaves_the_jobs_without_a_setting_alone(drive):
    runs, func = counting()
    env, driven = await drive(at(12, 0), JobSpec("x.often", func, interval_seconds=60))
    await driven.advance(30)
    before = driven.scheduler.sched.get_job("x.often").next_run_time
    await driven.scheduler.reschedule()
    assert driven.scheduler.sched.get_job("x.often").next_run_time == before
    await driven.advance(30)
    assert len(runs) == 1


async def test_a_slow_job_overlapping_its_next_tick_runs_once_and_the_tick_is_dropped(drive):
    gate, started = asyncio.Event(), []

    async def slow(ctx):
        started.append(ctx.clock.now())
        await gate.wait()

    env, driven = await drive(at(12, 0), JobSpec("x.slow", slow, interval_seconds=60))
    await driven.advance(60, wait=False)  # the first run starts and stays busy
    await driven.advance(60, wait=False)  # its next tick finds it still running
    assert len(started) == 1 and driven.skipped == ["x.slow"]
    gate.set()
    await driven.settle()
    await driven.advance(60)  # free again: the next tick runs
    assert len(started) == 2 and driven.skipped == ["x.slow"]


async def test_ticks_a_stalled_loop_missed_run_once_not_one_per_tick(drive):
    # The event loop was blocked for five minutes (a long import, a swapping server): the five missed minute ticks
    # run as one, not as a burst of reminders sweeps.
    runs, func = counting()
    env, driven = await drive(at(12, 0), JobSpec("x.often", func, interval_seconds=60))
    driven.clock.set(at(12, 5, 5))
    driven.scheduler.sched.wakeup()
    await driven.settle()
    assert len(runs) == 1 and driven.missed == []


@pytest.mark.parametrize(("late", "ran"), [(90, 1), (150, 0)])
async def test_a_fire_woken_late_runs_inside_the_two_minute_grace_and_is_dropped_after_it(drive, late, ran):
    runs, func = counting()
    env, driven = await drive(at(10, 59, 0), JobSpec("x.daily", func, schedule="11:00"))
    driven.clock.set(at(11, 0, 0) + timedelta(seconds=late))  # the loop was blocked past 11:00:00
    driven.scheduler.sched.wakeup()
    await driven.settle()
    assert len(runs) == ran
    assert driven.missed == ([] if ran else ["x.daily"])
