
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from planner.settings import STATE, default_of

if TYPE_CHECKING:
    from planner.context import AppContext

KEY = f"{STATE}ceilings"
MEMO = "ceilings.day"
SETTING = {"messages": "guest_daily_messages", "files": "guest_daily_files"}
OK, FIRST, OVER = "ok", "first", "over"  # within his day; the first past it (one line); past it again (silence)
DAY_DONE = "На сегодня всё: дневной лимит сообщений кончился. Завтра продолжим."
FREE = frozenset({"/forget"})  # his right to leave is never behind the ceiling


def owner_of(ctx: AppContext) -> AppContext:
    """The process's context (the owner's), whose settings hold the ceilings."""
    return ctx.access.main if ctx.access is not None else ctx


def exempt(text: str | None) -> bool:
    """A message no ceiling counts (/forget, with or without the bot's name)."""
    word = (text or "").strip().split(" ", 1)[0].split("@", 1)[0]
    return word in FREE


async def _day(ctx: AppContext) -> dict[str, Any]:
    today = ctx.clock.today().isoformat()
    day = ctx.extras.get(MEMO)
    if day is None:
        stored = await ctx.kv.get(KEY)
        day = stored if isinstance(stored, dict) else {}
    if day.get("day") != today:
        day = {"day": today, "messages": 0, "files": 0}
    ctx.extras[MEMO] = day
    return day


async def count(ctx: AppContext, what: str, n: int = 1, *, main: AppContext | None = None) -> str:
    """Count `n` of `what` (messages, files) for him today: OK within his ceiling, FIRST for the first count past it
    (an event limit:<what>), OVER after that. What is past the ceiling is counted too, it changes nothing."""
    if ctx.runs_instance:
        return OK
    raw = await (main or owner_of(ctx)).kv.get(SETTING[what])
    ceiling = int(raw) if raw not in (None, "") else int(default_of(SETTING[what]))
    day = await _day(ctx)
    was = int(day.get(what) or 0)
    day[what] = was + n
    await ctx.kv.set(KEY, day)
    if was + n <= ceiling:
        return OK
    if was > ceiling:
        return OVER
    await ctx.metrics.note("limit", what)
    return FIRST
