
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from planner.features.base import Feature, JobSpec
from planner.llm.base import LLM, TokenLimits

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.repo.small import UsageRepo

log = logging.getLogger(__name__)

TENANT_FEATURES = ("proactive", "study")
TENANT_FEATURE_JOBS = ("proactive.morning", "proactive.deadlines")
TENANT_MODEL = "GigaChat-2-Max"
DAILY_TOKENS = 40_000
MONTHLY_TOKENS = 1_000_000
GROUP_DAILY_TOKENS = 120_000
TENANT_SETTINGS: dict[str, object] = {"classes": [], "lab_day": None}
SEEDED = "state:tenant_seeded"
LIMITS_LOCK = "llm:tenant_limits"


async def seed_settings(ctx: AppContext) -> None:
    if await ctx.kv.get(SEEDED):
        return
    for key, value in TENANT_SETTINGS.items():
        await ctx.kv.set(key, value)
    await ctx.kv.set(SEEDED, True)


def tenant_features(features: list[Feature]) -> list[Feature]:
    return [f for f in features if f.name in TENANT_FEATURES]


def tenant_jobs(features: list[Feature]) -> list[JobSpec]:
    from planner.scheduler import tenant_core_jobs

    return tenant_core_jobs() + [j for f in features for j in f.jobs() if j.id in TENANT_FEATURE_JOBS]


def tenant_llm(main: AppContext, usage: UsageRepo, user_id: int, *,
               group_today: Callable[[], Awaitable[int]] | None = None) -> LLM:
    return LLM(providers=main.llm.providers, usage=usage, clock=main.clock,
               paid_daily_limit=main.settings.paid_daily_limit, only_model=TENANT_MODEL, session_tag=f"u{user_id}",
               limits=TokenLimits(DAILY_TOKENS, MONTHLY_TOKENS, GROUP_DAILY_TOKENS, group_today,
                                  lock=main.extras.setdefault(LIMITS_LOCK, asyncio.Lock())))


class Tenants:
    def __init__(self, main: AppContext) -> None:
        self.main = main
        self._people: dict[int, AppContext] = {}

    def get(self, user_id: int | None) -> AppContext | None:
        """An approved person's context (never the owner's: he is `main`)."""
        return self._people.get(user_id) if user_id is not None else None

    def contexts(self) -> list[AppContext]:
        return [self.main, *self._people.values()]

    async def tokens_today(self) -> int:
        today = self.main.clock.today()
        total = 0
        for ctx in list(self._people.values()):  # a person may join or leave while one count awaits
            total += sum(p + c for p, c in (await ctx.usage.tokens_between(today, today)).values())
        return total

    def add(self, ctx: AppContext) -> None:
        user_id = ctx.owner.id
        if user_id is None or ctx.is_main or user_id in self._people:
            raise ValueError("a tenant needs an id of his own")
        self._people[user_id] = ctx

    async def schedule(self, ctx: AppContext, jobs: list[JobSpec]) -> None:
        """His jobs on the owner's scheduler (one APScheduler for the process)."""
        from planner.scheduler import Scheduler

        if self.main.scheduler is None:
            raise RuntimeError("the owner's scheduler is not started")
        ctx.scheduler = Scheduler(ctx, shared=self.main.scheduler)
        await ctx.scheduler.start(jobs)

    async def remove(self, user_id: int) -> None:
        ctx = self._people.pop(user_id, None)
        if ctx is None:
            return
        if ctx.scheduler is not None:
            ctx.scheduler.shutdown()
        await ctx.inflight.wait()
        for feature in ctx.features:
            try:
                await feature.on_shutdown(ctx)
            except Exception:
                log.exception("feature %s failed to shut down for a tenant", feature.name)
        await ctx.db.close()

    async def close(self) -> None:
        for user_id in list(self._people):
            await self.remove(user_id)
