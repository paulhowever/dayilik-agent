
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from planner.services.notify import in_quiet_hours
from planner.topics import group_post

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

SENT = "state:group_news"  # {day, n}: posts of today
OUTBOX = "state:group_outbox"  # texts held by the quiet hours, oldest first


async def _sent(ctx: AppContext) -> dict[str, Any]:
    today = ctx.clock.today().isoformat()
    state = await ctx.kv.get(SENT) or {}
    return state if state.get("day") == today else {"day": today, "n": 0}


async def _send(ctx: AppContext, chat: int, text: str) -> int | None:
    state = await _sent(ctx)
    if state["n"] >= int(await ctx.kv.get("group_daily") or 0):
        log.info("group: daily limit, not posted: %.40s", text)
        return None
    with group_post():
        msg_id = await ctx.tg.send(text, chat_id=chat)  # raises when Telegram refuses (e.g. the bot left the chat)
    state["n"] += 1
    await ctx.kv.set(SENT, state)
    return msg_id


async def post(ctx: AppContext, text: str, *, defer: bool = True) -> bool:
    """True when it went out now. In quiet hours it waits for flush (defer) or does not go at all."""
    return await post_id(ctx, text, defer=defer) is not None


async def post_id(ctx: AppContext, text: str, *, defer: bool = True) -> int | None:
    """post(), with the id of the message when it went out now."""
    chat = ctx.settings.group_chat_id
    if chat is None:
        return None
    if in_quiet_hours(ctx.clock.now(), await ctx.kv.get("quiet_hours")):
        if defer:
            await ctx.kv.set(OUTBOX, [*(await ctx.kv.get(OUTBOX) or []), text])
        return None
    try:
        return await _send(ctx, chat, text)
    except Exception:
        log.exception("group: post failed")
        return None


async def flush(ctx: AppContext) -> None:
    """The night's news, once the quiet hours are over (within the daily limit; the rest is dropped)."""
    chat = ctx.settings.group_chat_id
    held = await ctx.kv.get(OUTBOX) or []
    if not held or chat is None or in_quiet_hours(ctx.clock.now(), await ctx.kv.get("quiet_hours")):
        return
    for n, text in enumerate(held):
        try:
            await _send(ctx, chat, str(text))
        except Exception:  # what is not sent yet waits for the next run
            log.exception("group: outbox post failed")
            await ctx.kv.set(OUTBOX, held[n:])
            return
    await ctx.kv.set(OUTBOX, [])
