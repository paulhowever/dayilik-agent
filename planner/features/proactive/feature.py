"""The proactive feature: four scheduled messages, their buttons."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from aiogram import Router

from planner.features.base import Feature, JobFunc, JobSpec, ctx_state
from planner.services import hints
from planner.services.access.wizard import Question, Reply
from planner.services.hints import MORNING_EMPTY_DAY, WELCOMED_DAY
from planner.services.setting_save import save_settings
from planner.settings import SettingSpec, documented
from planner.features.proactive import about, routines, store
from planner.features.proactive.common import deliver_why
from planner.features.proactive.deadlines import run_deadlines
from planner.features.proactive.evening import run_evening
from planner.features.proactive.handlers import build_router
from planner.features.proactive.morning import MORNING_DAY, run_morning
from planner.features.proactive.weekly import run_weekly

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.settings import SettingSpec
    from planner.services.bus import ItemEvent

log = logging.getLogger(__name__)


async def onboarding(_ctx: AppContext) -> Question:
    """The wizard's last question: the morning's time."""
    return Question("morning", 3, "Во сколько присылать план дня?",
                    tuple((f"{hour}:00", hour) for hour in ("08", "09", "10")), wizard_answer)


async def wizard_answer(ctx: AppContext, hour: str) -> Reply:
    """The deadlines follow the morning: five minutes later, as by default. A line for the wizard's summary."""
    await save_settings(ctx, {"morning_time": f"{hour}:00", "deadlines_time": f"{hour}:05"})
    return Reply(f"План дня: в {hour}:00", f"утро в {hour}:00", key="morning_time", value=f"{hour}:00")


async def morning_job(ctx: AppContext) -> None:
    if not ctx.runs_instance and await ctx.kv.get(MORNING_DAY) == ctx.clock.today().isoformat():
        return  # this day's morning went out or waits in the outbox (a guest's first one after «Согласен»)
    if await run_morning(ctx) is not None:
        await ctx.metrics.note("brief", "morning")
    else:
        await _empty_morning_line(ctx)


async def _empty_morning_line(ctx: AppContext) -> None:
    """A guest's first scheduled morning on an empty plan: one line, once in his life; after that, silence.
    Not on the day of his «Согласен»: the welcome has told him already (access.decisions.welcome)."""
    today = ctx.clock.today().isoformat()
    if ctx.runs_instance or await ctx.kv.get(MORNING_EMPTY_DAY) != today or await ctx.kv.get(WELCOMED_DAY) == today:
        return
    line = await hints.offer(ctx, "empty_morning", hints.Occasion())
    if not line:
        return
    sent, why = await deliver_why(ctx, "morning", line)
    if not sent and why != "quiet_hours":  # nothing went out and nothing waits: the line is still his
        await hints.take_back(ctx, next(d.key for d in ctx.discover if d.text == line))


async def deadlines_job(ctx: AppContext) -> None:
    # the next few days are left out only when the morning plan (sent or held for after quiet hours) lists them
    morning = await ctx.db.fetchval(
        "SELECT COUNT(*) FROM proactive_log WHERE day = ? AND kind = 'morning'"
        " AND (sent = 1 OR reason = 'quiet_hours')", (ctx.clock.today().isoformat(),))
    await run_deadlines(ctx, skip_morning=bool(morning))


async def evening_job(ctx: AppContext) -> None:
    if await run_evening(ctx) is not None:
        await ctx.metrics.note("brief", "evening")


async def weekly_job(ctx: AppContext) -> None:
    await run_weekly(ctx)


async def monthly_job(ctx: AppContext) -> None:
    from planner.features.proactive.monthly import run_monthly

    await run_monthly(ctx)  # does something only on the 1st


async def vault_out_job(ctx: AppContext) -> None:
    from planner.features.proactive.vault_out import export

    await export(ctx)


CATCH_UP = timedelta(minutes=30)


def _started(ctx: AppContext) -> dict[str, str]:
    """kind -> the day (ISO) this process started that run: proactive_log gets its row only after the send."""
    return ctx_state(ctx, "proactive:started", dict)


def scheduled(kind: str, job: JobFunc) -> JobFunc:
    """The cron run, marked before its long build (the model, tens of seconds): a catch-up that comes meanwhile
    (a restart a minute before the time) sees it and does not build a second one."""

    async def run(ctx: AppContext) -> None:
        _started(ctx)[kind] = ctx.clock.today().isoformat()
        await job(ctx)

    return run


def catch_up(kind: str, setting: str, job: JobFunc, *, first_of_month: bool = False) -> JobFunc:
    """A run missed by a restart: the jobstore lives in memory, so a deploy at 10:01 would silently eat the
    morning. Runs the job once when today's time passed less than CATCH_UP ago and proactive_log has no row of
    this kind today (sent, muted or held all count as «ran»)."""

    async def run(ctx: AppContext) -> None:
        from planner.scheduler import parse_schedule

        now = ctx.clock.now()
        if first_of_month and now.day != 1:
            return
        try:
            at = parse_schedule(str(await ctx.kv.get(setting)))
        except ValueError:
            return
        due = now.replace(hour=at["hour"], minute=at["minute"], second=0, microsecond=0)
        if not timedelta(0) <= now - due < CATCH_UP:
            return
        if await ctx.db.fetchval("SELECT 1 FROM proactive_log WHERE day = ? AND kind = ?",
                                 (now.date().isoformat(), kind)):
            return
        if _started(ctx).get(kind) == now.date().isoformat():
            return  # the cron run of today is still building it
        _started(ctx)[kind] = now.date().isoformat()
        log.info("catching up %s missed by a restart", kind)
        await job(ctx)

    return run


class ProactiveFeature(Feature):
    name = "proactive"
    priority = 30

    def _own_settings(self) -> list[SettingSpec]:
        return [
            documented("morning_time", "утренний план в «бот», ЧЧ:ММ"),
            documented("deadlines_time", "напоминания о сроках, сразу после утреннего плана"),
            documented("evening_time", "вечерняя проверка плана, ЧЧ:ММ"),
            documented("weekly_time", "итог недели, например sun 18:00"),
            documented("monthly_time", "итог месяца 1-го числа, ЧЧ:ММ"),
            documented("ask_mood", "вопрос «оценка дня» вечером"),
            documented("evening_check", "вечер — проверка твоего плана (false: полный разбор с переносами)"),
            documented("deadline_offsets", "за сколько дней до срока напоминать, например 7,3,1,0"),
            documented("vault_out", "итоги дней, недель и месяцев в ваулт Obsidian (raw/planner)"),
        ]

    def router(self) -> Router:
        return build_router()

    def settings(self) -> list[SettingSpec]:
        return self._own_settings()

    def jobs(self) -> list[JobSpec]:
        return [
            JobSpec("proactive.morning", scheduled("morning", morning_job), schedule_setting="morning_time",
                    after_start=catch_up("morning", "morning_time", morning_job)),
            JobSpec("proactive.deadlines", deadlines_job, schedule_setting="deadlines_time"),
            JobSpec("proactive.evening", scheduled("evening", evening_job), schedule_setting="evening_time",
                    after_start=catch_up("evening", "evening_time", evening_job)),
            JobSpec("proactive.weekly", weekly_job, schedule_setting="weekly_time"),
            JobSpec("proactive.monthly", scheduled("monthly", monthly_job), schedule_setting="monthly_time",
                    after_start=catch_up("monthly", "monthly_time", monthly_job, first_of_month=True)),
            JobSpec("proactive.vault_out", vault_out_job, interval_seconds=3600, after_start=vault_out_job),
        ]

    def help(self) -> list[str]:
        return [
            "/today — план на сегодня",
            "/review — вечерний разбор сейчас",
            "/routines — повторяющиеся дела («каждую сб купить воду», «раз в 2 недели стрижка»); "
            "/routines rm 2 — убрать",
            "/month — итог месяца картинкой (/month prev — прошлый месяц)",
        ]

    async def on_startup(self, ctx: AppContext) -> None:
        await ctx.db.apply_schema(store.SCHEMA + routines.SCHEMA)
        from planner.context import RoutinesApi

        ctx.routines_api = RoutinesApi(routines.overview, routines.add, routines.drop)  # the Mini App's screen
        if not ctx.runs_instance:
            ctx.onboarding += [about.name_question, about.occupation_question, onboarding]

    async def on_item_event(self, ctx: AppContext, event: ItemEvent) -> None:
        """Any change to an item restarts its "moved once without an answer" streak."""
        if event.item.id is not None:
            await store.clear_autoroll(ctx.db, event.item.id)
        if event.kind == "occurrence_done" and event.item.id is not None and routines.is_routine(event.item):
            await routines.mark(ctx.db, event.item.id, ctx.clock.today(), "done", ctx.clock.now())
