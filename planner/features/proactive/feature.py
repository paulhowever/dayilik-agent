
from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import Router

from planner.features.base import Feature, JobSpec
from planner.features.proactive import routines, store
from planner.features.proactive.deadlines import run_deadlines
from planner.features.proactive.draft_reply import handle_draft_reply
from planner.features.proactive.evening import run_evening
from planner.features.proactive.handlers import build_router
from planner.features.proactive.morning import run_morning
from planner.features.proactive.weekly import run_weekly

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage
    from planner.services.bus import ItemEvent


async def morning_job(ctx: AppContext) -> None:
    await run_morning(ctx)


async def deadlines_job(ctx: AppContext) -> None:
    # the next few days are left out only when the morning plan (sent or held for after quiet hours) lists them
    morning = await ctx.db.fetchval(
        "SELECT COUNT(*) FROM proactive_log WHERE day = ? AND kind = 'morning'"
        " AND (sent = 1 OR reason = 'quiet_hours')", (ctx.clock.today().isoformat(),))
    await run_deadlines(ctx, skip_morning=bool(morning))


async def evening_job(ctx: AppContext) -> None:
    await run_evening(ctx)


async def weekly_job(ctx: AppContext) -> None:
    await run_weekly(ctx)


async def monthly_job(ctx: AppContext) -> None:
    from planner.features.proactive.monthly import run_monthly

    await run_monthly(ctx)  # does something only on the 1st


class ProactiveFeature(Feature):
    name = "proactive"

    def router(self) -> Router:
        return build_router()

    def jobs(self) -> list[JobSpec]:
        return [
            JobSpec("proactive.morning", morning_job, schedule_setting="morning_time"),
            JobSpec("proactive.deadlines", deadlines_job, schedule_setting="deadlines_time"),
            JobSpec("proactive.evening", evening_job, schedule_setting="evening_time"),
            JobSpec("proactive.weekly", weekly_job, schedule_setting="weekly_time"),
            JobSpec("proactive.monthly", monthly_job, schedule_setting="monthly_time"),
        ]

    def help(self) -> list[str]:
        return [
            "/today — план на сегодня",
            "/review — вечерний разбор сейчас",
            "…",
            "…",
            "/month — итог месяца картинкой (/month prev — прошлый месяц)",
        ]

    async def on_startup(self, ctx: AppContext) -> None:
        await ctx.db.apply_schema(store.SCHEMA + routines.SCHEMA)

    async def pre_intake(self, ctx: AppContext, msg: IncomingMessage) -> bool:
        if msg.reply_to_msg_id is None or msg.edited_date is not None:
            return False
        draft = await store.load_draft(ctx.db, msg.chat_id, msg.reply_to_msg_id)
        if draft is None:
            return False
        await handle_draft_reply(ctx, msg, draft)
        return True

    async def on_item_event(self, ctx: AppContext, event: ItemEvent) -> None:
        """Any change to an item restarts its "moved once without an answer" streak."""
        if event.item.id is not None:
            await store.clear_autoroll(ctx.db, event.item.id)
        if event.kind == "occurrence_done" and event.item.id is not None and routines.is_routine(event.item):
            await routines.mark(ctx.db, event.item.id, ctx.clock.today(), "done", ctx.clock.now())
