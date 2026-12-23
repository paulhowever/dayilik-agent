"""Every person's context in the process: the owner's (main) and the approved people's, one each.

The middleware picks a person's context by his private chat or his own group (bot/middleware.py; the registry
«chat → person» in data/common.db, repo/users.ChatsRepo, kept here as a map); his jobs run on the owner's scheduler
under ids `<uid>:<job>`; removing him stops them, shuts his features down and closes his base. Moving him to another
chat (`move`) builds his context anew on the same base, without a restart.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date
from typing import TYPE_CHECKING, Any

from planner.features.base import JobSpec
from planner.llm.base import LLM, Reserved, TokenLimits
from planner.settings import STATE
from planner.storage import log_tag

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.repo.small import UsageRepo
    from planner.repo.users import ChatsRepo

    # builds his context (app.py: build_tenant on his chat from chat_of); a base given is the one to build on
    Opener = Callable[..., Awaitable[AppContext]]

log = logging.getLogger(__name__)

# --- a guest: his features and jobs are the packs' (planner/packs.guest_features) ---
# On GigaChat: then Pro when Max's pool is dry (the provider's fallbacks); never Ultra. Claude ignores this name.
TENANT_MODEL = "GigaChat-2-Max"
DAILY_TOKENS = 40_000  # a person's day by default: the owner's setting guest_daily_tokens (settings.py)
MONTHLY_TOKENS = 1_000_000  # likewise: the owner's setting guest_monthly_tokens
# Everyone but the owner together: his daily tokens × max_users, a net under the personal ceilings, not a shared pot
LIMITS_LOCK = "llm:tenant_limits"  # main.extras: one lock over all the people's ceilings (check + reservation)
LIMITS_RESERVED = "llm:tenant_reserved"  # main.extras: the tokens of the calls in flight, all the people's
# The owner's base: today's tokens of the people who left (revoke, /forget, the cleanup). The group's day only
# grows: leaving and coming back does not reset it. {"day", "kept": {id: his
# day while his folder stays — his base is summed again if he is back today}, "tokens": the wiped ones', no ids}
LEFT_TODAY = f"{STATE}tenants:left_today"
# Removing one person (revoke, /forget, the 90-day cleanup) waits this long for his handlers and jobs, not the
# process shutdown's GRACE: a GigaChat call alone may take 90 s. What still runs after it is cancelled, so his base
# never closes under it.
REMOVE_GRACE = 120.0
CANCEL_GRACE = 5.0


async def guest_daily_tokens(main: AppContext) -> int:
    """A person's day, the owner's setting; read at every check, so a change is live at once."""
    raw = await main.kv.get("guest_daily_tokens")
    return int(raw) if raw not in (None, "") else DAILY_TOKENS


async def guest_monthly_tokens(main: AppContext) -> int:
    """A person's month, the owner's setting; read at every check, so a change is live at once."""
    raw = await main.kv.get("guest_monthly_tokens")
    return int(raw) if raw not in (None, "") else MONTHLY_TOKENS


async def group_daily_tokens(main: AppContext) -> int:
    """Everyone but the owner together: the personal day × the places (max_users, the owner's among them)."""
    return await guest_daily_tokens(main) * int(await main.kv.get("max_users") or 0)


def tenant_llm(main: AppContext, usage: UsageRepo, user_id: int, *,
               group_today: Callable[[], Awaitable[int]] | None = None,
               on_tokens: Callable[[int], None] | None = None,
               note: Callable[[str, str], Awaitable[None]] | None = None) -> LLM:
    """His LLM over the owner's providers in the owner's LLM_ORDER (one key, token and stream for the process), his
    model on GigaChat, his cache sessions and ceilings; his tokens are counted in his own base."""
    return LLM(providers=main.llm.providers, usage=usage, clock=main.clock, paid_order=main.llm.paid_order,
               paid_daily_limit=main.settings.paid_daily_limit, only_model=TENANT_MODEL, session_tag=log_tag(user_id),
               limits=TokenLimits(lambda: guest_daily_tokens(main), lambda: guest_monthly_tokens(main),
                                  lambda: group_daily_tokens(main), group_today,
                                  lock=main.extras.setdefault(LIMITS_LOCK, asyncio.Lock()),
                                  reserved=main.extras.setdefault(LIMITS_RESERVED, Reserved()),
                                  on_tokens=on_tokens, on_event=note))


class Tenants:
    def __init__(self, main: AppContext) -> None:
        self.main = main
        self._people: dict[int, AppContext] = {}
        self._removing: dict[int, tuple[AppContext, asyncio.Event]] = {}  # a second remove waits for the first
        # The group's tokens today: summed over the bases once a day (and after someone joins), then kept by the calls
        # themselves (note_tokens). The sum ran on every guest call under the shared lock, one query per guest.
        self._today_for: date | None = None
        self._today_total = 0
        self._joined = 0  # bumped by add() and remove(): a count that started before it is not kept
        self._left_lock = asyncio.Lock()  # LEFT_TODAY is read and written back: one at a time
        self.chats: ChatsRepo | None = None  # the registry «chat → person» (load_chats at start)
        self._hosts: dict[int, int] = {}  # a person's own group → his id, the owner's row never in it
        self._moving: dict[int, asyncio.Event] = {}  # a remove waits for his move to swap the context
        self._target: dict[int, int | None] = {}  # his chat while his new context builds: chat_of only, not host
        self.opener: Opener | None = None  # app.py: how his context is built (the access service's open_tenant)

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

    def host(self, chat_id: int | None) -> int | None:
        """Whose own group this chat is (the registry), None for any other chat."""
        return self._hosts.get(chat_id) if chat_id is not None else None

    def chat_of(self, user_id: int) -> int | None:
        """His own group, None while he lives in his private chat (during a move: the chat he moves to)."""
        if user_id in self._target:
            return self._target[user_id]
        return next((c for c, u in self._hosts.items() if u == user_id), None)

    async def load_chats(self, repo: ChatsRepo) -> None:
        """The registry from data/common.db, before the people's contexts open (app.start_access). The owner's row
        is his PLANNER_CHAT_ID (app.owner_chat), never a person's route."""
        await repo.setup()
        owner = self.main.owner.id
        self.chats = repo
        self._hosts = {c.chat_id: c.user_id for c in await repo.all() if c.user_id != owner}

    def refusal(self, user_id: int, chat_id: int) -> str | None:
        """Why this chat can never be his group (the owner's chats, another person's group), None when it can."""
        return self._refused(user_id, chat_id)

    def _refused(self, user_id: int, chat_id: int) -> str | None:
        settings = self.main.settings
        if chat_id >= 0:
            return "not a group"
        if chat_id in (settings.group_chat_id, self.main.owner.chat_id):
            return "the owner's chat"
        if self._hosts.get(chat_id, user_id) != user_id:
            return "another person's group"
        return None

    async def move(self, user_id: int, chat_id: int | None) -> AppContext:
        """His context to his own group (`chat_id`) or back to his private chat (None), with no restart: the
        registry row first, then his context built anew on his open base; the next update gets it at once, while
        what the old one was doing finishes there (its features shut down after it; the base stays open). A
        refused chat is a ValueError, a failed build leaves him as he was (row, map, context, jobs)."""
        if self.chats is None or self.opener is None:
            raise RuntimeError("the chat registry is not loaded")
        old = self._people.get(user_id)
        if old is None or user_id in self._removing or user_id in self._moving:
            raise LookupError(f"{log_tag(user_id)} is not here to move")
        if chat_id is not None and (why := self._refused(user_id, chat_id)):
            raise ValueError(f"refusing to bind {chat_id}: {why}")
        was = self.chat_of(user_id)
        if was == chat_id:
            return old
        moving = self._moving[user_id] = asyncio.Event()
        try:
            await self._write(user_id, chat_id)
            self._target[user_id] = chat_id  # the opener builds on it; the middleware still routes by the old map
            try:
                new = await self.opener(user_id, old.db)
            except BaseException:
                await self._write(user_id, was)
                raise
            new.access = old.access
            jobs = list(old.scheduler.jobs) if old.scheduler is not None else []  # the same jobs, on the new context
            if old.scheduler is not None:
                old.scheduler.shutdown()  # before his new jobs: they take the same ids
            self._hosts = {c: u for c, u in self._hosts.items() if u != user_id}  # map and context in one step
            if chat_id is not None:
                self._hosts[chat_id] = user_id
            self._people[user_id] = new
            if jobs:
                await self.schedule(new, jobs)
        finally:
            self._target.pop(user_id, None)
            del self._moving[user_id]
            moving.set()
        log.info("%s moved to %s", log_tag(user_id), "his group" if chat_id is not None else "his private chat")
        await self._settle(old, REMOVE_GRACE)  # his work in flight ends on the old context, the move's caller aside
        for feature in old.features:
            try:
                await feature.on_shutdown(old)
            except Exception:
                log.exception("feature %s failed to shut down for a moved tenant", feature.name)
        return new

    async def _write(self, user_id: int, chat_id: int | None) -> None:
        assert self.chats is not None
        if chat_id is None:
            await self.chats.unbind(user_id)
        else:
            await self.chats.bind(user_id, chat_id, self.main.clock.now())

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
        async with self._left_lock:
            left = await self._left(today)
            back = [uid for uid in left["kept"] if int(uid) in self._people]
            if back:  # his kept folder is loaded again (approved again today): his own base counts his day
                for uid in back:
                    del left["kept"][uid]
                await self.main.kv.set(LEFT_TODAY, left)
        total = left["tokens"] + sum(left["kept"].values())
        for ctx in list(self._people.values()):  # a person may join or leave while one count awaits
            total += sum(p + c for p, c in (await ctx.usage.tokens_between(today, today)).values())
        if joined == self._joined:  # nobody joined or left meanwhile: it is whole
            self._today_for, self._today_total = today, total
        return total

    async def _left(self, today: date) -> dict[str, Any]:
        """LEFT_TODAY of today (another day's is empty)."""
        left = await self.main.kv.get(LEFT_TODAY)
        if not isinstance(left, dict) or left.get("day") != today.isoformat():
            return {"day": today.isoformat(), "kept": {}, "tokens": 0}
        return {"day": left["day"], "kept": {str(k): int(v) for k, v in (left.get("kept") or {}).items()},
                "tokens": int(left.get("tokens") or 0)}

    async def _leave(self, ctx: AppContext) -> None:
        """His tokens today stay in the group's day after his base closes (and after a restart: LEFT_TODAY)."""
        today = self.main.clock.today()
        try:
            spent = sum(p + c for p, c in (await ctx.usage.tokens_between(today, today)).values())
            async with self._left_lock:
                left = await self._left(today)
                left["kept"][str(ctx.owner.id)] = spent  # all of his day: his base held it
                await self.main.kv.set(LEFT_TODAY, left)
        except Exception:  # his removal goes on; the running count of this process still holds his tokens
            log.exception("the tokens of a leaving tenant were not kept")
            return
        self._joined += 1
        self._today_for = None  # the next ask sums the rest and LEFT_TODAY

    async def forgot(self, user_id: int) -> None:
        """His folder is gone (/forget, a wipe): his day stays in the group's as a number, without his id; coming back
        today he starts a new base, so nothing of it is counted twice."""
        async with self._left_lock:
            left = await self._left(self.main.clock.today())
            spent = left["kept"].pop(str(user_id), None)
            if spent is None:
                return
            left["tokens"] += spent
            await self.main.kv.set(LEFT_TODAY, left)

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

    async def remove(self, user_id: int, *, grace: float | None = None, leaving: bool = True) -> None:
        """Unload his context: jobs off, his running work finished or cancelled (`grace`, REMOVE_GRACE by default),
        features shut down, his base closed (his files stay). `leaving` (all but the shutdown): his tokens today stay
        in the group's day."""
        if user_id in self._moving:  # his context is being swapped: the new one is what goes
            await self._moving[user_id].wait()
        if user_id in self._removing:
            ctx, gone = self._removing[user_id]
            if asyncio.current_task() not in ctx.inflight:  # his own /forget is what the first waits for
                await gone.wait()
            return
        ctx = self._people.pop(user_id, None)
        if ctx is None:
            return
        self._joined += 1  # a count in progress may have missed him: not kept
        if not leaving:
            self._today_for = None
        gone = asyncio.Event()
        self._removing[user_id] = (ctx, gone)
        try:
            await self._unload(ctx, REMOVE_GRACE if grace is None else grace, leaving=leaving)
        finally:
            del self._removing[user_id]
            gone.set()

    async def _unload(self, ctx: AppContext, grace: float, *, leaving: bool) -> None:
        if ctx.scheduler is not None:
            ctx.scheduler.shutdown()
        await self._settle(ctx, grace)  # his running job or handler finishes (or is cancelled) before his base closes
        if leaving:  # after his work in flight booked its tokens
            await self._leave(ctx)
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
            await self.remove(user_id, grace=0, leaving=False)
