
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

FIRST_RECEIPT = ("<i>Понял не так — жми «Не то», запись исчезнет. Пиши как удобно, своими словами, хоть пачкой "
                 "сообщений.</i>")
# about his deeds and deadlines, never classes: a guest may be no student
FIRST_ANSWER = "<i>Спрашивать можно и про дела и дедлайны: «что завтра?», «какие дедлайны на неделе?»</i>"
EMPTY_MORNING = "…"
# kv days shared by the access welcome and the morning job (core and a feature meet only through these keys)
MORNING_EMPTY_DAY = "state:morning_empty_day"  # the day (ISO) a scheduled morning found the plan empty
WELCOMED_DAY = "state:welcomed_day"  # the day (ISO) of his «Согласен»: his first morning is the welcome's, not a hint's

SHOWN = "state:hint_last"  # the days (ISO) a limited hint showed, the last week's only
PER_DAY, PER_WEEK = 1, 3
USED = "used"  # a record's key once he uses the feature: its hint never shows


@dataclass(frozen=True)
class Occasion:

    text: str = ""


@dataclass(frozen=True)
class Discover:
    """One hint: `key` is its «state:» flag in his base, `where` the message it rides on («receipt», «answer»,
    «morning», «empty_morning»), `trigger` the occasion caught by code (none: any message there)."""

    key: str
    text: str
    where: str
    trigger: Callable[[AppContext, Occasion], Awaitable[bool]] | None = None
    first_day: bool = False  # a guest's first steps: never the host's, outside the day's and the week's limit


FIRST_DAY = (Discover("state:hint_receipt", FIRST_RECEIPT, "receipt", first_day=True),
             Discover("state:hint_answer", FIRST_ANSWER, "answer", first_day=True),
             Discover("state:hint_empty_morning", EMPTY_MORNING, "empty_morning", first_day=True))


def _week(days: object, today: date) -> list[str]:
    since = (today - timedelta(days=6)).isoformat()
    return [d for d in days if isinstance(d, str) and d >= since] if isinstance(days, list) else []


def _lock(ctx: AppContext) -> asyncio.Lock:
    return ctx.extras.setdefault("hints.lock", asyncio.Lock())


async def offer(ctx: AppContext, where: str, event: Occasion) -> str:
    """The hint line for the message being sent at `where` (bare, the caller adds it), or "" when none is due."""
    async with _lock(ctx):
        return await _offer(ctx, where, event)


async def _offer(ctx: AppContext, where: str, event: Occasion) -> str:
    if not await ctx.kv.get("hints"):
        return ""
    today = ctx.clock.today()
    shown = _week(await ctx.kv.get(SHOWN), today)
    limited = shown.count(today.isoformat()) >= PER_DAY or len(shown) >= PER_WEEK
    for record in ctx.discover:
        if record.where != where or (record.first_day and ctx.runs_instance) or (limited and not record.first_day):
            continue
        if await ctx.kv.get(record.key):
            continue
        try:
            if record.trigger is not None and not await record.trigger(ctx, event):
                continue
        except Exception:  # a hint is a bonus: the message it rides on goes out anyway
            log.exception("hint %s: the trigger failed", record.key)
            continue
        await ctx.kv.set(record.key, today.isoformat())
        if not record.first_day:
            await ctx.kv.set(SHOWN, [*shown, today.isoformat()])
        return record.text
    return ""


async def used(ctx: AppContext, key: str) -> None:
    """He uses the feature: its hint never shows (an already shown one stays shown)."""
    if not await ctx.kv.get(key):
        await ctx.kv.set(key, USED)


async def take_back(ctx: AppContext, key: str) -> None:
    day = await ctx.kv.get(key)
    await ctx.kv.set(key, False)
    if any(d.first_day for d in ctx.discover if d.key == key):
        return
    shown = await ctx.kv.get(SHOWN)
    if isinstance(day, str) and isinstance(shown, list) and day in shown:
        shown.remove(day)
        await ctx.kv.set(SHOWN, shown)
