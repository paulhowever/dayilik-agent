"""Routines: repeating lines of the plan («каждую сб купить воду»). A series is one item with meta.rrule; what happens
on a given day is kept per day in `routine_days` (done / skipped), so «Сделано» never closes the whole series.

Trainings and classes are series too but need no marking: they always happen. Only tasks and deadlines that
repeat are asked about in the evening check.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.features.proactive.common import active_between, occurrences, one_line
from planner.models import Item, ItemStatus, ItemType
from planner.text.repeat import describe

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.db import Database

SCHEMA = """
CREATE TABLE IF NOT EXISTS routine_days (
    item_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('done', 'skipped')),
    ts TEXT NOT NULL,
    PRIMARY KEY (item_id, day)
);
"""
MARKABLE = (ItemType.TASK, ItemType.DEADLINE)
GYM_TOPIC = "gym"


def is_routine(item: Item) -> bool:
    return bool(item.meta.get("rrule")) and not item.meta.get("schedule_key") and item.topic != GYM_TOPIC


def needs_marking(item: Item) -> bool:
    return is_routine(item) and item.type in MARKABLE and item.status == ItemStatus.ACTIVE


async def mark(db: Database, item_id: int, day: date, status: str, now: datetime) -> None:
    await db.execute(
        "INSERT INTO routine_days (item_id, day, status, ts) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (item_id, day) DO UPDATE SET status = excluded.status, ts = excluded.ts",
        (item_id, day.isoformat(), status, now.isoformat()),
    )


async def status_on(db: Database, item_id: int, day: date) -> str | None:
    row = await db.fetchone("SELECT status FROM routine_days WHERE item_id = ? AND day = ?", (item_id, day.isoformat()))
    return row[0] if row else None


async def routines(ctx: AppContext) -> list[Item]:
    return sorted((i for i in await ctx.items.recurring() if is_routine(i)), key=lambda i: i.id or 0)


async def due_unmarked(ctx: AppContext, day: date) -> list[Item]:
    """Routine tasks that happen on `day` and were not marked yet."""
    due = [i for _, i in await active_between(ctx, day, day + timedelta(days=1), types=MARKABLE)
           if needs_marking(i) and i.id]
    return [i for i in due if await status_on(ctx.db, i.id or 0, day) is None]


async def week_counts(ctx: AppContext, monday: date, today: date) -> tuple[int, int]:
    """(done, planned) routine days from Monday through today."""
    planned = done = 0
    for item in await routines(ctx):
        if item.type not in MARKABLE:
            continue
        days = occurrences(ctx, item, monday, today + timedelta(days=1))
        planned += len(days)
        for d in days:
            done += await status_on(ctx.db, item.id or 0, d) == "done"
    return done, planned


async def streak_text(ctx: AppContext, item: Item, today: date, weeks: int = 4) -> str:
    days = occurrences(ctx, item, today - timedelta(days=7 * weeks), today + timedelta(days=1))
    if not days:
        return ""
    done = sum([await status_on(ctx.db, item.id or 0, d) == "done" for d in days])
    return f"{done}/{len(days)} за {weeks} нед."


async def last_done(db: Database, item_id: int) -> date | None:
    row = await db.fetchone("SELECT MAX(day) FROM routine_days WHERE item_id = ? AND status = 'done'", (item_id,))
    return date.fromisoformat(row[0]) if row and row[0] else None


async def _last_text(ctx: AppContext, item: Item, today: date) -> str:
    day = await last_done(ctx.db, item.id or 0)
    if day is None:
        return "ещё не было"
    ago = (today - day).days  # «Сделано» under an older evening card may be today or before it, never later
    return f"последний раз {ago} дн. назад" if ago > 0 else "последний раз сегодня"


async def listing(ctx: AppContext) -> str:
    items = await routines(ctx)
    if not items:
        return ("Рутин пока нет. Напиши строку в плане: «каждую сб купить воду», «по пн и чт разобрать почту», "
                "«раз в 2 недели сменить фильтр», «раз в 2 недели стрижка».")
    today = ctx.clock.today()
    lines = ["🔁 <b>Рутины</b>"]
    for n, item in enumerate(items, 1):
        if item.type in MARKABLE:
            extra = " · ".join(filter(None, (await streak_text(ctx, item, today), await _last_text(ctx, item, today))))
        else:
            extra = "без отметок"
        lines.append(f"{n}. {escape(one_line(item.title))} — {describe(str(item.meta['rrule']))}"
                     f" · {extra}")
    lines.append("\n<i>Убрать: /routines rm 2</i>")
    return "\n".join(lines)


async def remove(ctx: AppContext, number: int) -> str:
    items = await routines(ctx)
    if not 1 <= number <= len(items):
        return "Нет такой рутины, номера смотри в /routines."
    item = items[number - 1]
    await ctx.actions.drop(item.id or 0)
    return f"Убрал рутину «{escape(one_line(item.title))}»."
