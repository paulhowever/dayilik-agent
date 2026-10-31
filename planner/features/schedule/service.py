
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.models import Item, ItemStatus, ItemType
from planner.text.dates import WEEKDAY_KEYS, WEEKDAY_SHORT, fmt_day, plan_week_monday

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
BYDAY = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


@dataclass(frozen=True)
class ClassSlot:
    key: str
    title: str
    day: int  # 0 = Monday
    start: time
    end: time
    weekly: bool

    def label(self) -> str:
        return f"{self.title} · {WEEKDAY_SHORT[self.day]} {self.start:%H:%M}–{self.end:%H:%M}"


def _hhmm(value: str) -> time:
    h, m = str(value).split(":")
    return time(int(h), int(m))


def parse_classes(raw: Any) -> list[ClassSlot]:
    slots = []
    for entry in raw or []:
        try:
            slots.append(ClassSlot(
                key=str(entry["key"]), title=str(entry["title"]), day=WEEKDAY_KEYS.index(entry["day"]),
                start=_hhmm(entry["start"]), end=_hhmm(entry["end"]), weekly=entry.get("every", "week") == "week",
            ))
        except (KeyError, ValueError, TypeError):
            log.warning("skipping an invalid entry in setting classes")
    return slots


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
            if current is None:
                await g.save(None, Item(
                    type=ItemType.EVENT, title=slot.title, status=ItemStatus.ACTIVE, topic="itmo",
                    start_at=_at(ctx, first, slot.start), end_at=_at(ctx, first, slot.end),
                    meta={"schedule_key": slot.key, "rrule": rrule},
                ))
                changes += 1
                continue
            start = ctx.clock.local(current.start_at) if current.start_at else None
            end = ctx.clock.local(current.end_at) if current.end_at else None
            same = (current.title == slot.title and current.meta.get("rrule") == rrule and start is not None
                    and start.timetz().replace(tzinfo=None) == slot.start and end is not None
                    and end.timetz().replace(tzinfo=None) == slot.end)
            if not same:
                await g.save(current, current.copy(
                    title=slot.title, start_at=_at(ctx, first, slot.start), end_at=_at(ctx, first, slot.end),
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


def _render(slots: list[ClassSlot], week: date, selected: list[str]) -> tuple[str, InlineKeyboardMarkup]:
    text = (f"…{fmt_day(week)} – {fmt_day(week + timedelta(days=6))}</b>\n"
            "…")
    rows = [[InlineKeyboardButton(text=("✅ " if s.key in selected else "☐ ") + s.label(),
                                  callback_data=f"s:t:{s.key}")] for s in slots]
    rows.append([InlineKeyboardButton(text="…", callback_data="s:ok"),
                 InlineKeyboardButton(text="…", callback_data="s:none")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def ask(ctx: AppContext, *, thread_id: int | None = None, direct: bool = False) -> int | None:
    slots = [s for s in await classes(ctx) if not s.weekly]
    if not slots:
        return None
    week = plan_week_monday(ctx.clock.today())
    if not direct and await ctx.db.fetchone("SELECT 1 FROM schedule_asks WHERE week = ?", (week.isoformat(),)):
        return None
    text, kb = _render(slots, week, [])
    if direct:
        msg_id = await ctx.tg.send(text, thread_id=thread_id, kb=kb)
    else:
        msg_id = await ctx.notifier.send("classes", text, topic="itmo", kb=kb, mute_topic="itmo")
    if msg_id is not None:
        await ctx.db.execute(
            "INSERT OR REPLACE INTO schedule_asks (msg_id, chat_id, week, created_at) VALUES (?, ?, ?, ?)",
            (msg_id, ctx.chat_id or 0, week.isoformat(), ctx.clock.now().isoformat()),
        )
    return msg_id


async def _row(ctx: AppContext, msg_id: int) -> dict[str, Any] | None:
    row = await ctx.db.fetchone("SELECT * FROM schedule_asks WHERE msg_id = ?", (msg_id,))
    return dict(row) if row else None


async def toggle(ctx: AppContext, msg_id: int, key: str) -> str:
    row = await _row(ctx, msg_id)
    if row is None or row["done"]:
        return "…"
    selected = json.loads(row["selected"])
    selected = [k for k in selected if k != key] if key in selected else [*selected, key]
    await ctx.db.execute("UPDATE schedule_asks SET selected = ? WHERE msg_id = ?", (json.dumps(selected), msg_id))
    slots = [s for s in await classes(ctx) if not s.weekly]
    text, kb = _render(slots, date.fromisoformat(row["week"]), selected)
    await ctx.tg.edit(msg_id, text, kb=kb)
    return "Отмечено" if key in selected else "Снято"


async def finish(ctx: AppContext, msg_id: int, *, none: bool = False) -> str:
    row = await _row(ctx, msg_id)
    if row is None or row["done"]:
        return "…"
    week = date.fromisoformat(row["week"])
    chosen = [] if none else json.loads(row["selected"])
    slots = {s.key: s for s in await classes(ctx) if not s.weekly}
    have = {(i.meta.get("schedule_key"), i.meta.get("week")) for i in await _class_items(ctx)}
    added: list[ClassSlot] = []
    async with ctx.actions.group("schedule", actor="user") as g:
        for key in chosen:
            slot = slots.get(key)
            if slot is None or (key, week.isoformat()) in have:
                continue
            day = week + timedelta(days=slot.day)
            await g.save(None, Item(
                type=ItemType.EVENT, title=slot.title, status=ItemStatus.ACTIVE, topic="itmo",
                start_at=_at(ctx, day, slot.start), end_at=_at(ctx, day, slot.end),
                meta={"schedule_key": key, "week": week.isoformat()},
            ))
            added.append(slot)
    await ctx.db.execute("UPDATE schedule_asks SET done = 1 WHERE msg_id = ?", (msg_id,))
    head = f"…{fmt_day(week)} – {fmt_day(week + timedelta(days=6))}</b>\n"
    body = "\n".join(f"• {escape(s.label())}" for s in added) if added else "…"
    await ctx.tg.edit(msg_id, head + body)
    return "…" if added else "…"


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
    lines.append("…")
    return "\n".join(lines)
