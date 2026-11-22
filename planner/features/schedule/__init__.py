"""Class timetable: weekly classes as recurring events."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import Router

from planner.features.base import Feature, JobSpec
from planner.settings import SettingSpec, documented
from planner.features.schedule import service

if TYPE_CHECKING:
    from planner.context import AppContext


async def ask_job(ctx: AppContext) -> None:
    await service.sync_weekly(ctx)


class ScheduleFeature(Feature):
    name = "schedule"

    def settings(self) -> list[SettingSpec]:
        return [
            documented("classes", "постоянные пары: JSON-список {key, title, day, start, end, every}"),
            documented("classes_question_time", "когда задавать этот вопрос, например sun 17:30"),
        ]

    def router(self) -> Router:
        from planner.features.schedule.handlers import build_router

        return build_router()

    def jobs(self) -> list[JobSpec]:
        return [JobSpec("schedule.ask", ask_job, schedule_setting="classes_question_time")]

    def help(self) -> list[str]:
        return ["/classes — расписание пар"]

    async def guest_help(self, ctx: AppContext) -> list[str]:
        """Another person's /help: the line once he has classes of his own (after his «Нет» to the group's study,
        not a word about classes)."""
        return self.help() if await ctx.kv.get("classes") else []

    async def on_startup(self, ctx: AppContext) -> None:
        await ctx.db.apply_schema(service.SCHEMA)
        await service.sync_weekly(ctx)
        ctx.setting_hooks.setdefault("classes", []).append(service.sync_weekly)  # /settings classes: sync now


feature = ScheduleFeature()

__all__ = ["ScheduleFeature", "feature"]
