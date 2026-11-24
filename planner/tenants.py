
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date
from typing import TYPE_CHECKING

from planner.features.base import JobSpec
from planner.llm.base import LLM, Reserved, TokenLimits
from planner.storage import log_tag

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.repo.small import UsageRepo

log = logging.getLogger(__name__)

# --- a guest: his features and jobs are the packs' (planner/packs.guest_features) ---
# On GigaChat: then Pro when Max's pool is dry (the provider's fallbacks); never Ultra. Claude ignores this name.
TENANT_MODEL = "GigaChat-2-Max"
DAILY_TOKENS = 40_000  # a person's day by default: the owner's setting guest_daily_tokens (settings.py)
MONTHLY_TOKENS = 1_000_000
# Everyone but the owner together: his daily tokens × max_users, a net under the personal ceilings, not a shared pot
LIMITS_LOCK = "llm:tenant_limits"  # main.extras: one lock over all the people's ceilings (check + reservation)
LIMITS_RESERVED = "llm:tenant_reserved"  # main.extras: the tokens of the calls in flight, all the people's
# Removing one person (revoke, /forget, the 90-day cleanup) waits this long for his handlers and jobs, not the
# process shutdown's GRACE: a GigaChat call alone may take 90 s. What still runs after it is cancelled, so his base
# never closes under it.
REMOVE_GRACE = 120.0
CANCEL_GRACE = 5.0


async def guest_daily_tokens(main: AppContext) -> int:
    """A person's day, the owner's setting; read at every check, so a change is live at once."""
    raw = await main.kv.get("guest_daily_tokens")
    return int(raw) if raw not in (None, "") else DAILY_TOKENS


async def group_daily_tokens(main: AppContext) -> int:
    """Everyone but the owner together: the personal day × the places (max_users, the owner's among them)."""
    return await guest_daily_tokens(main) * int(await main.kv.get("max_users") or 0)


def tenant_llm(main: AppContext, usage: UsageRepo, user_id: int, *,
               group_today: Callable[[], Awaitable[int]] | None = None,
               on_tokens: Callable[[int], None] | None = None) -> LLM:
    """His LLM over the owner's providers in the owner's LLM_ORDER (one key, token and stream for the process), his
    model on GigaChat, his cache sessions and ceilings; his tokens are counted in his own base."""
    return LLM(providers=main.llm.providers, usage=usage, clock=main.clock, paid_order=main.llm.paid_order,
               paid_daily_limit=main.settings.paid_daily_limit, only_model=TENANT_MODEL, session_tag=log_tag(user_id),
               limits=TokenLimits(lambda: guest_daily_tokens(main), MONTHLY_TOKENS, lambda: group_daily_tokens(main),
                                  group_today, lock=main.extras.setdefault(LIMITS_LOCK, asyncio.Lock()),
                                  reserved=main.extras.setdefault(LIMITS_RESERVED, Reserved()),
                                  on_tokens=on_tokens))


class Tenants:
    def __init__(self, main: AppContext) -> None:
        self.main = main
        self._people: dict[int, AppContext] = {}
        self._removing: dict[int, tuple[AppContext, asyncio.Event]] = {}  # a second remove waits for the first
        self._today_for: date | None = None
        self._today_total = 0
        self._joined = 0  # bumped by add() and remove(): a count that started before it is not kept

    def get(self, user_id: int | None) -> AppContext | None:
        """An approved person's context (never the owner's: he is `main`)."""
        return self._people.get(user_id) if user_id is not None else None

    def person(self, user_id: int | None) -> AppContext | None:
        """The context of whoever this Telegram id is: the owner's `main`, an approved person's own, and None for a
        stranger or for him while he is being removed (revoke, /forget: `remove` takes him out of the registry first,
        so a message arriving during it never gets a context whose base is closing)."""
        if user_id is None:
            return None
        if self.main.owner.is_owner(user_id):
            return self.main
        return self._people.get(user_id)

    def contexts(self) -> list[AppContext]:
        return [self.main, *self._people.values()]

    async def tokens_today(self) -> int:
        """Everyone's but the owner's tokens today (against the group ceiling): the running count of this process,
        summed from the bases at the first ask of a day and after a person joins or leaves; a new date (the clock's
        local midnight) starts it again."""
        today = self.main.clock.today()
        if self._today_for == today:
            return self._today_total
        joined = self._joined
        total = 0
        for ctx in list(self._people.values()):  # a person may join or leave while one count awaits
            total += sum(p + c for p, c in (await ctx.usage.tokens_between(today, today)).values())
        if joined == self._joined:  # nobody joined or left meanwhile: it is whole
            self._today_for, self._today_total = today, total
        return total

    def note_tokens(self, tokens: int) -> None:
        """A guest's call booked `tokens`: added to the running count (the model's `on_tokens`)."""
        if self._today_for == self.main.clock.today():
            self._today_total += tokens

    def add(self, ctx: AppContext) -> None:
        user_id = ctx.owner.id
        if user_id is None or ctx.runs_instance or user_id in self._people:
            raise ValueError("a tenant needs an id of his own")
        self._people[user_id] = ctx
        self._joined += 1
        self._today_for = None  # his base may already hold today's tokens: the next ask sums again

    async def schedule(self, ctx: AppContext, jobs: list[JobSpec]) -> None:
        """His jobs on the owner's scheduler (one APScheduler for the process)."""
        from planner.scheduler import Scheduler

        if self.main.scheduler is None:
            raise RuntimeError("the owner's scheduler is not started")
        ctx.scheduler = Scheduler(ctx, shared=self.main.scheduler)
        await ctx.scheduler.start(jobs)

    async def remove(self, user_id: int, *, grace: float | None = None) -> None:
        if user_id in self._removing:
            ctx, gone = self._removing[user_id]
            if asyncio.current_task() not in ctx.inflight:  # his own /forget is what the first waits for
                await gone.wait()
            return
        ctx = self._people.pop(user_id, None)
        if ctx is None:
            return
        self._joined += 1
        self._today_for = None
        gone = asyncio.Event()
        self._removing[user_id] = (ctx, gone)
        try:
            await self._unload(ctx, REMOVE_GRACE if grace is None else grace)
        finally:
            del self._removing[user_id]
            gone.set()

    async def _unload(self, ctx: AppContext, grace: float) -> None:
        if ctx.scheduler is not None:
            ctx.scheduler.shutdown()
        await self._settle(ctx, grace)  # his running job or handler finishes (or is cancelled) before his base closes
        for feature in ctx.features:
            try:
                await feature.on_shutdown(ctx)
            except Exception:
                log.exception("feature %s failed to shut down for a tenant", feature.name)
        await ctx.db.close()

    @staticmethod
    async def _settle(ctx: AppContext, grace: float) -> None:
        pending = ctx.inflight.others(asyncio.current_task())  # his own registry
        if not pending:
            return
        _, still = await asyncio.wait(pending, timeout=grace) if grace > 0 else (set(), pending)
        if not still:
            return
        log.warning("removing a tenant: cancelling %d handlers/jobs after %.0f s", len(still), grace)
        for task in still:
            task.cancel()
        await asyncio.wait(still, timeout=CANCEL_GRACE)

    async def close(self) -> None:
        """On the process shutdown, after the owner's scheduler and the in-flight work had their GRACE: whatever of
        theirs still runs is cancelled at once (docker stops the container soon)."""
        for user_id in list(self._people):
            await self.remove(user_id, grace=0)
