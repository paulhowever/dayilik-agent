
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

import httpx
from aiogram import Router

from planner.features.base import TAKEN, Feature, JobSpec, Route
from planner.settings import SettingSpec, documented
from planner.features.links import fam, gym, inbox, itmo, me, week, work
from planner.features.links.schema import SCHEMA
from planner.services.bus import ItemEvent

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage

log = logging.getLogger(__name__)


class LinksFeature(Feature):
    name = "links"
    priority = 40

    def __init__(self, *, http: httpx.AsyncClient | None = None, week_delay: float | None = 3.0) -> None:
        self.http = http
        self.week_delay = week_delay

    def settings(self) -> list[SettingSpec]:
        return [
            documented("me_review_time", "…"),
            documented("gym_days", "дни зала, например tue,thu"),
            documented("gym_goal_date", "дата цели по залу, ГГГГ-ММ-ДД"),
            documented("itmo_day", "день ИТМО (mon..sun) для списка лаб"),
            documented("inbox", "…"),
            documented("inbox_thread_id", "…"),
            documented("auto_delete_inbox", "…"),
            documented("week_board", "…"),
        ]

    def router(self) -> Router | None:
        from planner.features.links.handlers import build_router

        return build_router()

    def jobs(self) -> list[JobSpec]:
        return [
            JobSpec("links.week", week.week_job, schedule="00:05"),
            JobSpec("links.me_review", me.review_job, schedule_setting="me_review_time"),
        ]

    def help(self) -> list[str]:
        from planner.features.links.handlers import HELP

        return list(HELP)

    async def on_startup(self, ctx: AppContext) -> None:
        await ctx.db.apply_schema(SCHEMA)
        ctx.extras[week.EXTRAS_KEY] = week.WeekBoard(self.week_delay)
        ctx.pending_handlers[work.INTERVIEW_PENDING] = work.handle_interview_reply
        ctx.morning_sections.append(itmo.morning_section)
        ctx.morning_sections.append(gym.morning_section)
        ctx.reminder_rules.append(itmo.reminder_rule)

    async def pre_intake(self, ctx: AppContext, msg: IncomingMessage) -> Route | None:
        routed = await inbox.route(ctx, msg)
        if routed is not None:
            return routed
        if msg.topic in work.WORK_ROLES:
            return TAKEN if await work.handle_links(ctx, msg, self.http) else None
        if msg.topic == fam.ROLE:
            return TAKEN if await fam.handle_market(ctx, msg) else None
        return None

    async def on_item_event(self, ctx: AppContext, event: ItemEvent) -> None:
        if week.affects_week(event):
            week.board(ctx).touch(ctx)
        handlers: tuple[Callable[[AppContext, ItemEvent], Awaitable[None]], ...] = (
            gym.on_item_event, fam.on_item_event,
        )
        for handler in handlers:
            try:
                await handler(ctx, event)
            except Exception:
                log.exception("links: %s failed for item %s", handler.__module__, event.item.id)

    async def flush_week(self, ctx: AppContext) -> None:
        await week.board(ctx).flush(ctx)


feature = LinksFeature()

__all__ = ["LinksFeature", "feature"]
