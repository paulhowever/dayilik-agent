
from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import Router

from planner.features.base import Feature, JobSpec
from planner.features.schedule import service

if TYPE_CHECKING:
    from planner.context import AppContext


async def ask_job(ctx: AppContext) -> None:
    await service.sync_weekly(ctx)
    if await ctx.kv.get("classes_ask"):
        await service.ask(ctx)


class ScheduleFeature(Feature):
    name = "schedule"

    def router(self) -> Router:
        from planner.features.schedule.handlers import build_router

        return build_router()

    def jobs(self) -> list[JobSpec]:
        return [JobSpec("schedule.ask", ask_job, schedule_setting="classes_question_time")]

    def help(self) -> list[str]:
        return ["…"]

    async def on_startup(self, ctx: AppContext) -> None:
        await ctx.db.apply_schema(service.SCHEMA)
        await service.sync_weekly(ctx)


feature = ScheduleFeature()

__all__ = ["ScheduleFeature", "feature"]
