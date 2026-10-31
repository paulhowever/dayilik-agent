"""Shared helpers: delivery (proactive or direct reply), item dates incl. recurring ones, line bits."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardMarkup
from dateutil.rrule import rrulestr

from planner.models import Item, ItemStatus, ItemType
from planner.text.dates import MONTH_SHORT

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

SUMMARY = "summary"
DAY_TYPES = (ItemType.EVENT, ItemType.DEADLINE, ItemType.TASK)


@dataclass(frozen=True)
class Target:
    """A direct reply to the owner's command. No target means a proactive message via the notifier."""

    chat_id: int
    thread_id: int | None
    reply_to: int | None = None


async def deliver(
    ctx: AppContext, kind: str, text: str, kb: InlineKeyboardMarkup | None = None, target: Target | None = None
) -> tuple[int, int] | None:
    """Send and return (chat_id, msg_id); None when the notifier suppressed or deferred the message."""
    if target is None:
        msg_id = await ctx.notifier.send(kind, text, topic=SUMMARY, kb=kb, mute_topic=SUMMARY)
        if msg_id is None:
            return None
        return int(ctx.tg.chat_id or ctx.chat_id or 0), msg_id
    msg_id = await ctx.tg.send(text, thread_id=target.thread_id, kb=kb, reply_to=target.reply_to,
                               chat_id=target.chat_id)
    return target.chat_id, msg_id



def day_start(ctx: AppContext, day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=ctx.clock.tz)


def planned_day(ctx: AppContext, item: Item) -> date | None:
    return ctx.clock.local(item.start_at).date() if item.start_at else None


def hhmm(ctx: AppContext, item: Item) -> str | None:
    """Start time for timed items, None for all-day or undated ones."""
    if item.start_at is None or item.all_day:
        return None
    return f"{ctx.clock.local(item.start_at):%H:%M}"


def occurrences(ctx: AppContext, item: Item, start: date, end: date) -> list[date]:
    if item.start_at is None:
        return []
    first = ctx.clock.local(item.start_at)
    rule = item.meta.get("rrule")
    if not rule:
        return [first.date()] if start <= first.date() < end else []
    lo = day_start(ctx, start)
    hi = day_start(ctx, end) - timedelta(seconds=1)
    for dtstart in (first, first.replace(tzinfo=None)):  # UNTIL may be UTC or floating
        try:
            rr = rrulestr(str(rule), dtstart=dtstart)
            if dtstart.tzinfo is None:
                found = rr.between(lo.replace(tzinfo=None), hi.replace(tzinfo=None), inc=True)
            else:
                found = rr.between(lo, hi, inc=True)
            return sorted({d.date() for d in found})
        except (ValueError, TypeError):
            continue
    log.warning("item %s has an unreadable rrule", item.id)
    return [first.date()] if start <= first.date() < end else []


async def _recurring(ctx: AppContext) -> list[Item]:
    rows = await ctx.db.fetchall(
        "SELECT * FROM items WHERE status = ? AND meta LIKE ?", (ItemStatus.ACTIVE.value, '%"rrule"%')
    )
    return [i for i in (Item.from_row(r) for r in rows) if i.meta.get("rrule")]


async def active_between(
    ctx: AppContext, start: date, end: date, *, types: tuple[ItemType, ...] = DAY_TYPES, recurring: bool = True
) -> list[tuple[date, Item]]:
    dated = await ctx.items.query(
        statuses=[ItemStatus.ACTIVE], types=types, start_from=day_start(ctx, start), start_before=day_start(ctx, end)
    )
    found = [(ctx.clock.local(i.start_at).date(), i) for i in dated if i.start_at and not i.meta.get("rrule")]
    if recurring:
        for item in await _recurring(ctx):
            if item.type in types:
                found += [(d, item) for d in occurrences(ctx, item, start, end)]
    found.sort(key=lambda p: (p[0], hhmm(ctx, p[1]) or "", p[1].id or 0))
    return found


# --- text bits ----------------------------------------------------------------------------------

def left_text(days: int) -> str:
    if days == 0:
        return "сегодня"
    if days == 1:
        return "завтра"
    if days > 1:
        return f"через {days} дн."
    return f"просрочен на {-days} дн."


def matches_word(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "матч"
    return "матча" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "матчей"


def one_line(text: str) -> str:
    return " ".join(text.split())


def week_range(monday: date) -> str:
    """'19–25 окт' or '26 окт – 1 нояб'."""
    sunday = monday + timedelta(days=6)
    if monday.month == sunday.month:
        return f"{monday.day}–{sunday.day} {MONTH_SHORT[sunday.month - 1]}"
    return f"{monday.day} {MONTH_SHORT[monday.month - 1]} – {sunday.day} {MONTH_SHORT[sunday.month - 1]}"
