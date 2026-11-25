"""Start and stop of the process: work in flight, the ordered shutdown, a failed feature, the catch-up runs.

aiogram does not wait for running handlers when polling stops, and the scheduler's jobs are plain tasks: without
this a message being parsed (the LLM takes up to 90 s) or a sync in the middle of a write would meet a closed
database on every auto-deploy.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

T = TypeVar("T")
GRACE = 95.0  # seconds to finish handlers and jobs: a model call ends by llm.base.CALL_DEADLINE (75); docker
# stop_grace_period is 120

STOPPING = "lifecycle:stopping"  # the owner's ctx.extras: calls made first thing, for work that only waits its turn


class InFlight:
    """Tasks running an update handler or a job, so the shutdown can wait for them."""

    def __init__(self, parent: InFlight | None = None) -> None:
        self._tasks: set[asyncio.Task] = set()
        self._parent = parent

    def child(self) -> InFlight:
        """A person's own registry: what runs in it is also the process's, so he can be removed without waiting
        for anyone else's work."""
        return InFlight(self)

    async def run(self, work: Awaitable[T]) -> T:
        task = asyncio.current_task()
        registries = []
        node: InFlight | None = self
        while node is not None:
            registries.append(node)
            node = node._parent
        # a run nested in the same task (the update's run, then the person's) adds only where the task is not yet
        # and removes only what it added: the inner end must not drop it from the outer's registry
        added = [r for r in registries if task not in r._tasks] if task is not None else []
        for registry in added:
            registry._tasks.add(task)
        try:
            return await work
        finally:
            for registry in added:
                registry._tasks.discard(task)

    def __contains__(self, task: object) -> bool:
        return task in self._tasks

    def others(self, task: asyncio.Task | None) -> set[asyncio.Task]:
        """The registered tasks but this one (the caller's own, which must not wait for itself)."""
        return {t for t in self._tasks if t is not task}

    def __len__(self) -> int:
        return len(self._tasks)

    async def wait(self, grace: float = GRACE) -> bool:
        """True when everything finished in time (the caller's own task is not waited for)."""
        pending = self._tasks - {asyncio.current_task()}
        if not pending:
            return True
        _, still = await asyncio.wait(pending, timeout=grace)
        if still:
            log.warning("shutdown: %d handlers/jobs still running after %.0f s", len(still), grace)
        return not still


async def shutdown(ctx: AppContext, *, close_session: Awaitable[None] | None = None) -> None:
    """After polling has stopped: scheduler, in-flight work, features, database, the bot's HTTP session."""
    from planner.webapp.server import stop_webapp

    for stop in ctx.extras.get(STOPPING, []):
        stop()
    await stop_webapp(ctx)  # no new Mini App request; the running ones are in inflight below
    if ctx.scheduler is not None:
        ctx.scheduler.shutdown()
    await ctx.inflight.wait()
    if ctx.tenants is not None:  # the other people's contexts: their features and bases
        await ctx.tenants.close()
    if ctx.access is not None:  # data/common.db
        await ctx.access.repo.db.close()
    for feature in ctx.features:
        try:
            await feature.on_shutdown(ctx)
        except Exception:
            log.exception("feature %s failed to shut down", feature.name)
    aclose = getattr(ctx.llm, "aclose", None)
    if aclose is not None:
        try:
            await aclose()
        except Exception:
            log.exception("closing the LLM providers failed")
    await ctx.db.close()
    if close_session is not None:
        await close_session
