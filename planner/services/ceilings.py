"""A guest's ceilings a day on messages and files: the owner's settings
guest_daily_messages and guest_daily_files, read at every count, so a change is live at once. The owner is never
counted.

The count lives in the owner's context (memory) and the owner's base (state:), by his id and the day: neither a restart
nor his /forget (his base goes, a new one comes) opens his day again. Only today's ids are kept: a new date starts
it empty. Messages are counted by the access middleware: the first one past the ceiling gets one line, the
rest silence till midnight. Files are counted in media/vision, which the chat and the Mini App share."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from planner.settings import STATE, default_of

if TYPE_CHECKING:
    from planner.context import AppContext

KEY = f"{STATE}ceilings"  # the owner's base: {"day", "people": {id: {"messages", "files"}}}
MEMO = "ceilings.day"  # the owner's ctx.extras: the same dict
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


async def of(main: AppContext, what: str) -> int:
    """A guest's ceiling on `what` (messages, files) a day: the owner's setting, its default when blank."""
    raw = await main.kv.get(SETTING[what])
    return int(raw) if raw not in (None, "") else int(default_of(SETTING[what]))


async def _day(main: AppContext) -> dict[str, Any]:
    today = main.clock.today().isoformat()
    day = main.extras.get(MEMO)
    if day is None:
        stored = await main.kv.get(KEY)
        day = main.extras.setdefault(MEMO, stored if isinstance(stored, dict) else {})
    if day.get("day") != today or not isinstance(day.get("people"), dict):
        day.clear()
        day.update({"day": today, "people": {}})
    return day


async def count(ctx: AppContext, what: str, n: int = 1, *, main: AppContext | None = None) -> str:
    """Count `n` of `what` (messages, files) for him today: OK within his ceiling, FIRST for the first count past it
    (an event limit:<what>), OVER after that. What is past the ceiling is counted too, it changes nothing."""
    if ctx.runs_instance:
        return OK
    main = main or owner_of(ctx)
    ceiling = await of(main, what)
    day = await _day(main)
    his = day["people"].setdefault(str(ctx.owner.id), {})
    was = int(his.get(what) or 0)
    his[what] = was + n
    await main.kv.set(KEY, day)
    if was + n <= ceiling:
        return OK
    if was > ceiling:
        return OVER
    await ctx.metrics.note("limit", what)
    return FIRST
