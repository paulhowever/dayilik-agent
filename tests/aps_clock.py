"""A real AsyncIOScheduler on the fake clock.

APScheduler reads the time through `datetime.now` in four modules; `on_fake_time` points them at a FixedClock, and
`Driven.advance()` moves the clock, wakes the scheduler and waits until everything that became due has finished.
Jobs fire the way they do in production (the executor, `max_instances`, `coalesce`, the misfire grace), but no test
sleeps and nothing depends on the wall clock.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import apscheduler.executors.base as _executors
import apscheduler.schedulers.base as _schedulers
import apscheduler.triggers.date as _date
import apscheduler.triggers.interval as _interval
from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MAX_INSTANCES,
    EVENT_JOB_MISSED,
    EVENT_JOB_SUBMITTED,
    JobEvent,
    JobSubmissionEvent,
)

from planner.features.base import JobSpec
from planner.scheduler import Scheduler


def on_fake_time(monkeypatch, clock) -> None:
    """Every `datetime.now(tz)` APScheduler makes answers with `clock.now()`."""

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            now = clock.now()
            return now.astimezone(tz) if tz is not None else now.replace(tzinfo=None)

    for module in (_schedulers, _executors, _date, _interval):
        monkeypatch.setattr(module, "datetime", FakeDatetime)


class Driven:
    """A started `planner.scheduler.Scheduler` plus the bookkeeping to wait for what it fires."""

    def __init__(self, scheduler: Scheduler, clock) -> None:
        self.scheduler = scheduler
        self.clock = clock
        self.skipped: list[str] = []  # firings dropped because the job was still running (max_instances)
        self.missed: list[str] = []  # runs dropped because they were woken later than misfire_grace_time
        self._handed = 0  # runs handed to the executor
        self._done = 0  # runs finished (executed or missed)
        self._moved = asyncio.Event()
        scheduler.sched.add_listener(
            self._seen,
            EVENT_JOB_SUBMITTED | EVENT_JOB_EXECUTED | EVENT_JOB_ERROR | EVENT_JOB_MISSED | EVENT_JOB_MAX_INSTANCES)

    def _seen(self, event) -> None:
        if event.code == EVENT_JOB_SUBMITTED and isinstance(event, JobSubmissionEvent):
            self._handed += len(event.scheduled_run_times)
        elif event.code == EVENT_JOB_MAX_INSTANCES and isinstance(event, JobEvent):
            self.skipped.append(event.job_id)
        else:
            if event.code == EVENT_JOB_MISSED and isinstance(event, JobEvent):
                self.missed.append(event.job_id)
            self._done += 1
        self._moved.set()

    async def settle(self, *, wait: bool = True) -> None:
        """Let the scheduler process its wake-up, then (wait) until every run it handed out has finished."""
        await asyncio.sleep(0)
        while wait and self._done < self._handed:
            self._moved.clear()
            await self._moved.wait()

    async def advance(self, seconds: float, *, wait: bool = True) -> None:
        self.clock.set(self.clock.now() + timedelta(seconds=seconds))
        self.scheduler.sched.wakeup()
        await self.settle(wait=wait)

    async def advance_to(self, when: datetime, *, wait: bool = True) -> None:
        await self.advance((when - self.clock.now()).total_seconds(), wait=wait)

    def jobs(self) -> list[str]:
        return sorted(job.id for job in self.scheduler.sched.get_jobs())

    async def close(self) -> None:
        self.scheduler.shutdown()
        await asyncio.sleep(0)


async def start(ctx, jobs: list[JobSpec]) -> Driven:
    """What `app.main` does with the scheduler: build it, add the jobs, start it."""
    scheduler = Scheduler(ctx)
    driven = Driven(scheduler, ctx.clock)
    await scheduler.start(jobs)
    await driven.settle()
    return driven
