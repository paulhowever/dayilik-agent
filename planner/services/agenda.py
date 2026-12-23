"""What happens when: local days, occurrences of recurring items, items on a range of days, trainings held.

One implementation for the proactive messages, the pinned week, /gym, the monthly digest and the rhythm, so
they never disagree on a series' UNTIL or on how many trainings took place.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING

from dateutil.rrule import rrulestr

from planner.models import Item, ItemStatus, ItemType, PlanEventKind

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

DAY_TYPES = (ItemType.EVENT, ItemType.DEADLINE, ItemType.TASK)
GYM = "gym"


def day_start(ctx: AppContext, day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=ctx.clock.tz)


def local_day(ctx: AppContext, when: datetime) -> date:
    return ctx.clock.local(when).date()


def planned_day(ctx: AppContext, item: Item) -> date | None:
    return local_day(ctx, item.start_at) if item.start_at else None


def hhmm(ctx: AppContext, item: Item) -> str | None:
    """Start time for timed items, None for all-day or undated ones."""
    if item.start_at is None or item.all_day:
        return None
    return f"{ctx.clock.local(item.start_at):%H:%M}"


def occurrence_starts(ctx: AppContext, item: Item, start: date, end: date) -> list[datetime]:
    """Local start datetimes in [start, end); meta["rrule"] series are expanded (UNTIL in UTC or floating), the days
    in meta["skip"] (ISO dates: one occurrence cancelled or moved, services/chat_actions) left out."""
    if item.start_at is None:
        return []
    skip = set(item.meta.get("skip") or [])
    first = ctx.clock.local(item.start_at)
    rule = item.meta.get("rrule")
    if not rule:
        return [first] if start <= first.date() < end else []
    lo = day_start(ctx, start)
    hi = day_start(ctx, end) - timedelta(seconds=1)
    for dtstart in (first, first.replace(tzinfo=None)):  # UNTIL may be UTC or floating
        try:
            rr = rrulestr(str(rule), dtstart=dtstart)
            if dtstart.tzinfo is None:
                found = [d.replace(tzinfo=ctx.clock.tz)
                         for d in rr.between(lo.replace(tzinfo=None), hi.replace(tzinfo=None), inc=True)]
            else:
                found = [ctx.clock.local(d) for d in rr.between(lo, hi, inc=True)]
            return sorted(d for d in found if d.date().isoformat() not in skip)
        except (ValueError, TypeError):
            continue
    log.warning("item %s has an unreadable rrule", item.id)
    return [first] if start <= first.date() < end else []


def occurrences(ctx: AppContext, item: Item, start: date, end: date) -> list[date]:
    """Days in [start, end) on which the item happens."""
    return sorted({d.date() for d in occurrence_starts(ctx, item, start, end)})


async def active_between(
    ctx: AppContext, start: date, end: date, *, types: tuple[ItemType, ...] = DAY_TYPES, recurring: bool = True,
    statuses: tuple[ItemStatus, ...] = (ItemStatus.ACTIVE,), topic: str | None = None,
) -> list[tuple[date, Item]]:
    """Items happening in [start, end) as (day, item), recurring series expanded, by day and time."""
    dated = await ctx.items.query(statuses=statuses, types=types, topic=topic, start_from=day_start(ctx, start),
                                  start_before=day_start(ctx, end), recurring=False)
    found = [(local_day(ctx, i.start_at), i) for i in dated if i.start_at]
    if recurring:
        for item in await ctx.items.recurring(statuses, types=types, topic=topic):
            found += [(d, item) for d in occurrences(ctx, item, start, end)]
    found.sort(key=lambda p: (p[0], hhmm(ctx, p[1]) or "", p[1].id or 0))
    return found


async def training_marks(ctx: AppContext, start: date, end: date) -> set[date]:
    """Days in [start, end) with a «тренировка выполнена» mark (by the day it was planned for)."""
    rows = await ctx.db.fetchall("SELECT ts, planned_for FROM plan_events WHERE kind = ?",
                                 (PlanEventKind.TRAINING_DONE.value,))
    days = set()
    for row in rows:
        day = date.fromisoformat(row["planned_for"]) if row["planned_for"] else local_day(
            ctx, datetime.fromisoformat(row["ts"]))
        if start <= day < end:
            days.add(day)
    return days


async def trainings_done(ctx: AppContext, start: date, end: date) -> int:
    """Trainings that took place in [start, end), at most one a day.

    Marked ones always count. In check mode (evening_check, the owner's default) trainings need no mark: a planned
    training on a day that has come counts as held too, so /gym, the week, the month and the rhythm agree."""
    days = await training_marks(ctx, start, end)
    if await ctx.kv.get("evening_check"):
        until = min(end, ctx.clock.today() + timedelta(days=1))
        if start < until:
            days |= {d for d, _ in await active_between(ctx, start, until, types=(ItemType.EVENT, ItemType.TASK),
                                                        statuses=(ItemStatus.ACTIVE, ItemStatus.DONE), topic=GYM)}
    return len(days)


# --- sport matches (the sport feature makes them; the morning and the evening show his teams' ones) --------------

def is_own(item: Item, team_ids: set[int]) -> bool:
    """A match of one of his teams (setting sport_teams), by ESPN team id."""
    return any(int(t) in team_ids for t in item.meta.get("teams") or [] if str(t).isdigit())


async def own_team_ids(ctx: AppContext) -> set[int]:
    ids = set()
    for entry in await ctx.kv.get("sport_teams") or []:
        try:
            ids.add(int(entry["id"]))
        except (KeyError, ValueError, TypeError):
            continue
    return ids
