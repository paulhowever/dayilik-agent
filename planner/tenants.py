
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from planner.features.base import JobSpec

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)


class Tenants:
    def __init__(self, main: AppContext) -> None:
        self.main = main
        self._people: dict[int, AppContext] = {}

    def get(self, user_id: int | None) -> AppContext | None:
        """An approved person's context (never the owner's: he is `main`)."""
        return self._people.get(user_id) if user_id is not None else None

    def contexts(self) -> list[AppContext]:
        return [self.main, *self._people.values()]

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
        for feature in ctx.features:
            try:
                await feature.on_shutdown(ctx)
            except Exception:
                log.exception("feature %s failed to shut down for a tenant", feature.name)
        await ctx.db.close()

    async def close(self) -> None:
        for user_id in list(self._people):
            await self.remove(user_id)
