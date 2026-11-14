"""Class timetable (setting `classes`): weekly classes are recurring events."""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from html import escape
from typing import TYPE_CHECKING


from planner.models import Item, ItemStatus, ItemType
from planner.services import subjects
from planner.text.dates import fmt_day, plan_week_monday
from planner.text.repeat import BYDAY
from planner.text.schedule import ClassSlot, parse_classes

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS schedule_asks (
    msg_id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    week TEXT NOT NULL,
    selected TEXT NOT NULL DEFAULT '[]',
    done INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
"""


async def classes(ctx: AppContext) -> list[ClassSlot]:
    return parse_classes(await ctx.kv.get("classes"))


def _at(ctx: AppContext, day: date, t: time) -> datetime:
    return datetime.combine(day, t, tzinfo=ctx.clock.tz)


async def _class_items(ctx: AppContext) -> list[Item]:
    return [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE], types=[ItemType.EVENT])
            if i.meta.get("schedule_key")]


# --- weekly classes -----------------------------------------------------------------------------


async def sync_weekly(ctx: AppContext) -> int:
    """One recurring event per weekly class; created, updated after a settings change, dropped if removed."""
    today = ctx.clock.today()
    raw = await ctx.kv.get("classes")
    slots = parse_classes(raw)
    # A broken setting must not take classes off the plan: create and update, but drop nothing.
    broken = not isinstance(raw, list) or len(slots) != len(raw)
    weekly = [s for s in slots if s.weekly]
    existing = {i.meta["schedule_key"]: i for i in await _class_items(ctx) if i.meta.get("rrule")}
    changes = 0
    async with ctx.actions.group("schedule", actor="bot", background=True) as g:
        for slot in weekly:
            first = today + timedelta(days=(slot.day - today.weekday()) % 7)
            rrule = f"FREQ=WEEKLY;BYDAY={BYDAY[slot.day]}"
            current = existing.get(slot.key)
            subject = await subjects.named(ctx, slot.title)  # «английский (обяз.)» is his subject's when it names it
            if current is None:
                await g.save(None, Item(
                    type=ItemType.EVENT, title=slot.title, status=ItemStatus.ACTIVE, topic="itmo", subject=subject,
                    start_at=_at(ctx, first, slot.start), end_at=_at(ctx, first, slot.end),
                    meta={"schedule_key": slot.key, "rrule": rrule},
                ))
                changes += 1
                continue
            start = ctx.clock.local(current.start_at) if current.start_at else None
            end = ctx.clock.local(current.end_at) if current.end_at else None
            same = (current.title == slot.title and current.subject == subject and current.meta.get("rrule") == rrule
                    and start is not None
                    and start.timetz().replace(tzinfo=None) == slot.start and end is not None
                    and end.timetz().replace(tzinfo=None) == slot.end)
            if not same:
                await g.save(current, current.copy(
                    title=slot.title, subject=subject, start_at=_at(ctx, first, slot.start),
                    end_at=_at(ctx, first, slot.end),
                    meta={**current.meta, "rrule": rrule},
                ))
                changes += 1
        keys = {s.key for s in weekly}
        for key, item in existing.items():
            if key not in keys and not broken:
                await g.save(item, item.copy(status=ItemStatus.DROPPED))
                changes += 1
    return changes


# --- irregular classes: the Sunday question -------------------------------------------------------


async def overview(ctx: AppContext) -> str:
    slots = await classes(ctx)
    weekly = [s for s in slots if s.weekly]
    irregular = [s for s in slots if not s.weekly]
    week = plan_week_monday(ctx.clock.today())
    this_week = sorted((i for i in await _class_items(ctx) if i.meta.get("week") == week.isoformat()),
                       key=lambda i: i.start_at or datetime.min.replace(tzinfo=ctx.clock.tz))
    lines = ["🎓 <b>Расписание</b>"]
    lines += [f"каждую неделю: {escape(s.label())}" for s in weekly]
    lines += [f"раз в 2–3 недели: {escape(s.label())}" for s in irregular]
    if this_week:
        lines.append("\nна этой неделе: " + ", ".join(f"{escape(i.title)} ({fmt_day(i.start_at)})"
                                                     for i in this_week if i.start_at))
    return "\n".join(lines)
