"""What the bot says in the groupmates' chat (GROUP_CHAT_ID, the group feature) on its own (moved classes, links,
slots, the morning): the owner's quiet hours hold here too (night news waits in a small outbox), and at most
group_daily posts a day. Answers are not counted: to commands, to «@бот …» (the group feature, record — a
groupmate asked for it; their own cap is group_daily_tokens) and the relay of the owner's itmo
lines (he wrote those himself).
Homework the bot read from a course site is its own news: relay posts it through here. A service, not part of
the group feature, so signup (sheets flagged «в беседу») posts here without importing the group feature.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from planner.services.notify import in_quiet_hours
from planner.topics import group_post

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

SENT = "state:group_news"  # {day, n}: posts of today
OUTBOX = "state:group_outbox"  # texts held by the quiet hours, oldest first


# the model's work for the chat (the group feature says the same; a test holds them together): one cap
CHAT_TASKS = ("group_ask", "group_record")


def _n(n: int) -> str:
    return f"{n:,}".replace(",", " ")


async def spend_line(ctx: AppContext) -> str | None:
    """/status: the chat's fresh tokens today against group_daily_tokens, and over 7 days. None without a chat."""
    if ctx.group_chat is None:
        return None
    today = ctx.clock.today()
    limit = int(await ctx.kv.get("group_daily_tokens") or 0)
    week = 0
    for n in range(7):
        week += await ctx.usage.task_tokens(today - timedelta(days=n), *CHAT_TASKS, fresh=True)
    day = await ctx.usage.task_tokens(today, *CHAT_TASKS, fresh=True)
    return f"Беседа: {_n(day)} из {_n(limit)} токенов сегодня, за 7 дней {_n(week)}"


async def _sent(ctx: AppContext) -> dict[str, Any]:
    today = ctx.clock.today().isoformat()
    state = await ctx.kv.get(SENT) or {}
    return state if state.get("day") == today else {"day": today, "n": 0}


async def quiet(ctx: AppContext) -> bool:
    """The owner's quiet hours, in this chat too unless group_quiet is off."""
    return bool(await ctx.kv.get("group_quiet")) and in_quiet_hours(ctx.clock.now(), await ctx.kv.get("quiet_hours"))


async def can_post(ctx: AppContext) -> bool:
    """Within group_daily today (the quiet hours are the caller's)."""
    return (await _sent(ctx))["n"] < int(await ctx.kv.get("group_daily") or 0)


def _lock(ctx: AppContext) -> asyncio.Lock:
    """One lock for the counter and the outbox: read, send, count (or append) — parallel posts wait."""
    return ctx.extras.setdefault("group_send_lock", asyncio.Lock())


async def _send(ctx: AppContext, chat: int, text: str, reply_to: int | None = None) -> int | None:
    async with _lock(ctx):
        return await _send_locked(ctx, chat, text, reply_to)


async def _send_locked(ctx: AppContext, chat: int, text: str, reply_to: int | None = None) -> int | None:
    state = await _sent(ctx)
    if state["n"] >= int(await ctx.kv.get("group_daily") or 0):
        log.info("group: daily limit, not posted")
        return None
    with group_post():  # raises when Telegram refuses (e.g. the bot left the chat)
        msg_id = await ctx.tg.send(text, chat_id=chat, reply_to=reply_to)
    state["n"] += 1
    await ctx.kv.set(SENT, state)
    return msg_id


async def post(ctx: AppContext, text: str, *, defer: bool = True) -> bool:
    """True when it went out now. In quiet hours it waits for flush (defer) or does not go at all."""
    return await post_id(ctx, text, defer=defer) is not None


async def post_id(ctx: AppContext, text: str, *, defer: bool = True) -> int | None:
    """post(), with the id of the message when it went out now."""
    chat = ctx.group_chat
    if chat is None:
        return None
    if await quiet(ctx):
        if defer:
            async with _lock(ctx):  # two night posts at once: both read the outbox, the second write kept one
                await ctx.kv.set(OUTBOX, [*(await ctx.kv.get(OUTBOX) or []), text])
        return None
    try:
        return await _send(ctx, chat, text)
    except Exception:  # the chat refusing never breaks the owner's ping or the job that called
        log.exception("group: post failed")
        return None


async def reply(ctx: AppContext, text: str, reply_to: int, *, kb: Any = None) -> int | None:
    """An answer to «@бот …» in the chat (the group feature, record): asked for, so not counted in group_daily; in
    quiet hours it does not go (a question waits for no morning)."""
    chat = ctx.group_chat
    if chat is None or await quiet(ctx):
        return None
    try:
        with group_post():
            return await ctx.tg.send(text, chat_id=chat, reply_to=reply_to, kb=kb)
    except Exception:
        log.exception("group: reply failed")
        return None


async def flush(ctx: AppContext) -> None:
    """The night's news, once the quiet hours are over (within the daily limit; the rest is dropped)."""
    chat = ctx.group_chat
    if chat is None or not await ctx.kv.get(OUTBOX) or await quiet(ctx):
        return
    while True:
        async with _lock(ctx):  # each post leaves the outbox right after it went: a stop midway repeats none
            held = await ctx.kv.get(OUTBOX) or []
            if not held:
                return
            try:
                await _send_locked(ctx, chat, str(held[0]))
            except Exception:  # what is not sent yet waits for the next run
                log.exception("group: outbox post failed")
                return
            await ctx.kv.set(OUTBOX, held[1:])
