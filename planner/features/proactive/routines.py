"""Routines: repeating lines of the plan («каждую сб купить воду»). A series is one item with meta.rrule; what happens
on a given day is kept per day in `routine_days` (done / skipped), so «Сделано» never closes the whole series.

Trainings and classes are series too but need no marking: they always happen. Only tasks and deadlines that
repeat are asked about in the evening check.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from planner.features.proactive.common import active_between, occurrences, one_line
from planner.models import IncomingMessage, Item, ItemStatus, ItemType
from planner.text.repeat import describe, parse_repeat
from planner.text.segment import Segment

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


async def counted_days(ctx: AppContext, item: Item, start: date, today: date) -> tuple[int, int]:
    """(done, planned) days of a routine from `start` through `today`. Past days count whether marked or not; today only
    once it is marked: before the evening card an unmarked day is no miss yet (a routine made a second ago would read
    «0/1»). Days before the series began are never planned: its rrule starts at the item's first day."""
    planned = done = 0
    for d in occurrences(ctx, item, start, today + timedelta(days=1)):
        status = await status_on(ctx.db, item.id or 0, d)
        if d == today and status is None:
            continue
        planned += 1
        done += status == "done"
    return done, planned


async def week_counts(ctx: AppContext, monday: date, today: date) -> tuple[int, int]:
    """(done, planned) routine days from Monday through today."""
    planned = done = 0
    for item in await routines(ctx):
        if item.type in MARKABLE:
            d, p = await counted_days(ctx, item, monday, today)
            done, planned = done + d, planned + p
    return done, planned


async def streak_text(ctx: AppContext, item: Item, today: date, weeks: int = 4) -> str:
    done, planned = await counted_days(ctx, item, today - timedelta(days=7 * weeks), today)
    return f"{done}/{planned} за {weeks} нед." if planned else ""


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


# --- the Mini App's «Рутины» screen, reached through ctx.routines_api ---------

NOT_UNDERSTOOD = "не понял повтор: «каждую сб купить воду», «раз в 2 недели стрижка»"
SCREEN_TOPIC = "summary"  # every person's plan has it (ctx.plan_roles); the screen has no topic to say


async def overview(ctx: AppContext) -> list[dict[str, Any]]:
    """His routines as /routines lists them: the rule in words, done/planned over 4 weeks, the last done day."""
    today = ctx.clock.today()
    rows = []
    for item in await routines(ctx):
        done, planned = await counted_days(ctx, item, today - timedelta(days=28), today) \
            if item.type in MARKABLE else (0, 0)
        last = await last_done(ctx.db, item.id or 0)
        rule = str(item.meta["rrule"])
        rows.append({"id": item.id, "title": one_line(item.title), "rule": rule, "rule_text": describe(rule),
                     "done": done, "planned": planned, "last_done": last.isoformat() if last else None})
    return rows


async def add(ctx: AppContext, text: str) -> dict[str, Any]:
    """A phrase from the screen read by the same rules as a line of the plan (parse_repeat, Parser.apply_repeat), no
    model: without a repeat nothing is written. One journal group (/undo, «Отменить»); the same open routine twice is
    the one already there, marked «existing»: no group was written, so the screen offers no «Отменить» for it."""
    text = one_line(text)[:200]
    if parse_repeat(text) is None:
        return {"error": NOT_UNDERSTOOD}
    now = ctx.clock.now()
    msg = IncomingMessage(chat_id=0, msg_id=0, thread_id=None, date=now, text=text, topic=SCREEN_TOPIC)
    item = Item(type=ItemType.TASK, title=text, status=ItemStatus.ACTIVE, topic=SCREEN_TOPIC)
    ctx.parser.apply_repeat(msg, Segment(idx=0, text=text, hash=""), item)
    if not item.title.strip():
        return {"error": NOT_UNDERSTOOD}  # only the rule, no deed («каждую сб»)
    rule = str(item.meta["rrule"])
    twin = next((i for i in await routines(ctx) if i.title == item.title and i.meta.get("rrule") == rule), None)
    if twin is not None:  # nothing written, so nothing for «Отменить»: /undo would take back an earlier action
        return {"id": twin.id, "title": one_line(twin.title), "rule_text": describe(rule), "existing": True}
    async with ctx.actions.group("create") as g:
        saved = await g.save(None, item)
    return {"id": saved.id, "title": one_line(saved.title), "rule_text": describe(rule)}


async def drop(ctx: AppContext, item_id: int, title: str) -> dict[str, Any] | None:
    """✕ on the screen: that routine of his, by its id and the title he saw there, as /routines rm does (journal,
    /undo). None when it is no longer there or no longer that (the chat changed the list): nothing is dropped."""
    item = next((i for i in await routines(ctx) if i.id == item_id), None)
    if item is None or one_line(item.title) != title:
        return None
    await ctx.actions.drop(item_id)
    return {"removed": one_line(item.title)}
