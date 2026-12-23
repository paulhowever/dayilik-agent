"""«Скажи раз в N дней, пока сломано»: a sync that fails (my.itmo not answering, a sign-up
sheet closed, the homework site down) says one line in «бот» at its first failure, then not more often than every
DAYS days while it stays broken; its first success forgets it. Never in the morning: the line is its own.

The state is one kv row, STATE: {key: when the last line went, ISO}. The line goes through the notifier (quiet
hours defer it, the daily limit counts it); a line the limit or a mute dropped is not remembered, so the next
failure tries again.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.context import AppContext

STATE = "state:broken"
DAYS = 3
KIND = "sync_broken"


async def failed(ctx: AppContext, key: str, text: str, *, days: int = DAYS) -> bool:
    """`key` failed now: say `text` in «бот» if it was not said within `days`. True: the line went (or waits for
    the end of the quiet hours)."""
    state = dict(await ctx.kv.get(STATE) or {})
    now = ctx.clock.now()
    told = state.get(key)
    if isinstance(told, str):
        try:
            if now - datetime.fromisoformat(told) < timedelta(days=days):
                return False
        except ValueError:
            pass  # a broken row: say it again
    _, why = await ctx.notifier.send_why(KIND, text, topic="bot")
    if why not in (None, "quiet_hours"):  # dropped (the limit, a mute): the next failure tries again
        return False
    state[key] = now.isoformat()
    await ctx.kv.set(STATE, state)
    return True


async def fixed(ctx: AppContext, key: str) -> None:
    """`key` works again: its next failure is a first one."""
    state = dict(await ctx.kv.get(STATE) or {})
    if state.pop(key, None) is not None:
        await ctx.kv.set(STATE, state)
