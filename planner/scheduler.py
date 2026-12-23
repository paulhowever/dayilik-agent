"""APScheduler wiring: cron jobs from JobSpecs; times come from runtime settings and can change live."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from planner import logtag, tg
from planner.features.base import JobFunc, JobSpec
from planner.settings import DEFAULT_SETTINGS
from planner.storage import log_tag
from planner.text.ru import plural
from planner.text.schedule import parse_schedule

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

START_DELAY = 60  # seconds after the start for JobSpec.after_start: the bot is polling by then
CATCH_UP = timedelta(minutes=30)  # a cron run missed by a restart this recently still runs, once
# The general catch-up of a missed cron run waits until the after_start jobs had their turn: the morning's own
# catch-up (proactive) writes proactive_log, which the deadlines' catch-up reads to leave out what the morning listed
# (both at START_DELAY would send the deadlines twice). The morning may wait on the LLM, hence two minutes, not seconds.
CATCH_UP_DELAY = START_DELAY + 120
REPORT_DELAY = 60  # seconds the guests' failing jobs are gathered into one message to the owner
REPORT_JOB = "core.job_reports"


async def _outbox_job(ctx: AppContext) -> None:
    await ctx.notifier.flush_outbox()


async def _changes_job(ctx: AppContext) -> None:
    from planner.services.changes import announce_changes

    await announce_changes(ctx)


async def _calendar_retry_job(ctx: AppContext) -> None:
    await ctx.calendar.retry_pending()


async def _calendar_busy_job(ctx: AppContext) -> None:
    await ctx.calendar.refresh_busy()


async def _heartbeat_job(ctx: AppContext) -> None:
    """A file touched every minute while Telegram answers: deploy/watchdog.sh tells the owner when it goes stale.

    A live scheduler alone proves nothing: the file is written only after a recent successful Bot API call
    (planner/liveness.py), so a dead polling loop, a revoked token or a lost route to Telegram stop it too.
    """
    from planner import liveness

    if liveness.TELEGRAM is not None and not liveness.TELEGRAM.fresh():
        log.warning("heartbeat skipped: no successful Telegram call for %d s", liveness.FRESH_SECONDS)
        return
    path = Path(ctx.settings.data_dir) / "heartbeat"
    try:
        path.write_text(ctx.clock.now().isoformat(), encoding="utf-8")
    except OSError as exc:
        log.warning("heartbeat not written: %s", type(exc).__name__)


async def _pinned_job(ctx: AppContext) -> None:
    from planner.services.pinned import sync_pinned

    await sync_pinned(ctx)


async def _reminders_job(ctx: AppContext) -> None:
    from planner.services.reminders import send_due

    await send_due(ctx)


async def _housekeeping_job(ctx: AppContext) -> None:
    from planner.services.housekeeping import housekeeping

    await housekeeping(ctx)


async def _vault_job(ctx: AppContext) -> None:
    await ctx.vault.reindex()


async def _access_job(ctx: AppContext) -> None:
    if ctx.access is not None and ctx.runs_instance:  # revoked and inactive folders, turned-away requests
        await ctx.access.daily()


async def _looks_job(ctx: AppContext) -> None:
    """A look of deploy/peek.sh into his base: told within the hour after his quiet hours."""
    from planner.services import access_log, rights

    if rights.is_person(ctx):
        await access_log.tell(ctx)


CORE_JOBS = [
    JobSpec("core.outbox", _outbox_job, interval_seconds=300),
    JobSpec("core.changes", _changes_job, interval_seconds=300, after_start=_changes_job),  # the night's deploy line
    JobSpec("core.calendar_retry", _calendar_retry_job, interval_seconds=300),
    JobSpec("core.calendar_busy", _calendar_busy_job, interval_seconds=3600, after_start=_calendar_busy_job),
    JobSpec("core.pinned", _pinned_job, schedule="07:00"),
    JobSpec("core.heartbeat", _heartbeat_job, interval_seconds=60),
    JobSpec("core.reminders", _reminders_job, interval_seconds=60),
    JobSpec("core.housekeeping", _housekeeping_job, schedule="04:30"),
    JobSpec("core.vault", _vault_job, interval_seconds=600, after_start=_vault_job),
    JobSpec("core.access", _access_job, schedule="10:00"),
]
# Another person's only: the owner's base has no «Кто заглядывал» to tell.
PERSON_JOBS = [JobSpec("core.looks", _looks_job, interval_seconds=3600)]


# A tenant's core jobs: his outbox, reminders, cleanup and the looks he is told of. The rest are the process's
# (heartbeat) or the owner's integrations (calendar, pinned plan, vault).
TENANT_CORE = ("core.outbox", "core.reminders", "core.housekeeping")


def tenant_core_jobs() -> list[JobSpec]:
    return [job for job in CORE_JOBS if job.id in TENANT_CORE] + PERSON_JOBS


def _last_run_key(job: JobSpec) -> str:
    return f"state:last_run:{job.id}"


class Scheduler:
    """One context's jobs. The owner's owns the process's APScheduler; a tenant's adds his jobs to it (shared=the
    owner's Scheduler) under ids `<uid>:<job>`, and its shutdown removes only them."""

    def __init__(self, ctx: AppContext, *, shared: Scheduler | None = None) -> None:
        self.ctx = ctx
        self.sched = shared.sched if shared is not None else AsyncIOScheduler(timezone=ctx.clock.tz)
        self.owns = shared is None
        self.prefix = "" if self.owns else f"{ctx.owner.id}:"
        self.tag = "" if self.owns else log_tag(ctx.owner.id)  # in every line of his jobs (planner/logtag.py)
        self.log_prefix = f"{self.tag}:" if self.tag else ""
        self.jobs: list[JobSpec] = []
        self.root = self if shared is None else shared  # a tenant's failing job is the owner's to see
        self.held: dict[tuple[str, str], list[str]] = {}  # (job, what about it) -> prefixes of the guests', root only

    def _runner(self, job: JobSpec, func: JobFunc | None = None, *, record: bool = False):
        async def run_job() -> None:
            key = f"state:job_fail:{job.id}"
            if record:  # before the run: one killed halfway is lost rather than sent twice
                try:
                    await self.ctx.kv.set(_last_run_key(job), self.ctx.clock.now().isoformat())
                except Exception:
                    log.exception("job %s: last run not recorded", self.log_prefix + job.id)
            try:
                await self.ctx.inflight.run((func or job.func)(self.ctx))
            except Exception as exc:
                log.exception("job %s failed", self.log_prefix + job.id)
                await self._report(key, job.id, f"⚠️ задача {{}} упала{{}}: {type(exc).__name__}", once_a_day=True)
                return
            if await self.ctx.kv.get(key):
                await self.ctx.kv.set(key, None)
                await self._report(None, job.id, "✅ задача {} снова работает{}")

        async def run() -> None:
            with logtag.tagged(self.tag), tg.background():  # a person's answer goes before what the jobs send
                await run_job()

        return run

    async def _report(self, key: str | None, job_id: str, line: str, *, once_a_day: bool = False) -> None:
        """One line in «бот» about a failing job (once a day per job, no message texts) and when it recovers. The
        owner's at once; the guests' are gathered for REPORT_DELAY (report_people)."""
        try:
            if key is not None:
                today = self.ctx.clock.today().isoformat()
                if once_a_day and await self.ctx.kv.get(key) == today:
                    return
                await self.ctx.kv.set(key, today)
            if self.owns:
                await self.ctx.tg.send(line.format(job_id, ""), thread_id=await self.ctx.bot_thread())
                return
            self.root.held.setdefault((job_id, line), []).append(self.prefix)
            if self.sched.get_job(REPORT_JOB) is None:
                at = self.root.ctx.clock.now() + timedelta(seconds=REPORT_DELAY)
                self.sched.add_job(self.root.report_people, DateTrigger(at, timezone=self.root.ctx.clock.tz),
                                   id=REPORT_JOB, misfire_grace_time=600)
        except Exception:  # reporting must never break the scheduler
            log.exception("job report failed")

    async def report_people(self) -> None:
        """What happened to the guests' jobs since the last one: one message, a line per job and error, whoever many
        they are (one alone is named, as before)."""
        held, self.held = self.held, {}
        lines = []
        for (job_id, line), who in held.items():
            if len(who) == 1:
                lines.append(line.format(who[0] + job_id, ""))
            else:
                lines.append(line.format(job_id, f" у {len(who)} {plural(len(who), 'человека', 'человек', 'человек')}"))
        if not lines:
            return
        try:
            with tg.background():
                await self.ctx.tg.send("\n".join(lines), thread_id=await self.ctx.bot_thread())
        except Exception:
            log.exception("job report failed")

    async def _trigger(self, job: JobSpec) -> CronTrigger | IntervalTrigger:
        if job.interval_seconds:
            return IntervalTrigger(seconds=job.interval_seconds, timezone=self.ctx.clock.tz)
        spec = job.schedule
        if job.schedule_setting:
            spec = await self.ctx.kv.get(job.schedule_setting) or spec
        if not spec:
            raise ValueError(f"job {job.id} has no schedule")
        try:
            kwargs = parse_schedule(spec)
        except (ValueError, AttributeError):
            default = DEFAULT_SETTINGS.get(job.schedule_setting or "") or job.schedule
            if not default:
                raise
            log.warning("bad schedule for %s, using the default", job.id)  # never crash-loop on a typo
            kwargs = parse_schedule(default)
        return CronTrigger(timezone=self.ctx.clock.tz, **kwargs)

    async def _missed(self, job: JobSpec, trigger: CronTrigger) -> bool:
        """The last scheduled time passed less than CATCH_UP ago and the recorded last run is older than it. With
        no record (the first start of this code, a new job) nothing is known, so nothing runs."""
        now = self.ctx.clock.now()
        due = trigger.get_next_fire_time(None, now - CATCH_UP)
        if due is None or due > now:
            return False
        last = await self.ctx.kv.get(_last_run_key(job))
        if not last:
            return False
        try:
            return datetime.fromisoformat(str(last)) < due
        except ValueError:
            return False

    async def start(self, jobs: list[JobSpec]) -> None:
        self.jobs = list(jobs)
        at = self.ctx.clock.now() + timedelta(seconds=START_DELAY)
        catch_at = self.ctx.clock.now() + timedelta(seconds=CATCH_UP_DELAY)
        for job in self.jobs:
            trigger = await self._trigger(job)
            cron = isinstance(trigger, CronTrigger)
            self.sched.add_job(
                self._runner(job, record=cron), trigger, id=self.prefix + job.id, replace_existing=True,
                misfire_grace_time=120, coalesce=True, max_instances=1,
            )
            if job.after_start is not None:  # runs at every start; the proactive ones catch up by their own log
                self.sched.add_job(self._runner(job, job.after_start), DateTrigger(at, timezone=self.ctx.clock.tz),
                                   id=f"{self.prefix}{job.id}:start", replace_existing=True, misfire_grace_time=600)
            elif isinstance(trigger, CronTrigger) and await self._missed(job, trigger):
                log.info("catching up %s missed by a restart", self.log_prefix + job.id)
                self.sched.add_job(self._runner(job, record=True),
                                   DateTrigger(catch_at, timezone=self.ctx.clock.tz),
                                   id=f"{self.prefix}{job.id}:catch_up", replace_existing=True,
                                   misfire_grace_time=600)
        if self.owns:
            self.sched.start()

    async def reschedule(self) -> None:
        for job in self.jobs:
            if job.schedule_setting:
                try:
                    self.sched.reschedule_job(self.prefix + job.id, trigger=await self._trigger(job))
                except ValueError:
                    log.warning("invalid schedule for %s, keeping the previous one", job.id)

    def shutdown(self) -> None:
        if not self.owns:
            for job in self.sched.get_jobs():
                if job.id.startswith(self.prefix):
                    job.remove()
            return
        if self.sched.running:
            self.sched.shutdown(wait=False)
