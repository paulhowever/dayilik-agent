"""The plan as the oracle compares it: every field a person would care about, read from the base."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime, time
from typing import Any

from planner.context import AppContext
from planner.models import Item, ItemStatus, ItemType
from planner.services.rights import SETTINGS_ALLOWED

RULE = "FREQ=WEEKLY;BYDAY="


@dataclass(frozen=True)
class Entry:
    """One item. day and end_day are ISO dates, time and end are HH:MM; repeats: the weekdays of a series."""

    title: str
    type: str = "task"
    day: str | None = None
    time: str | None = None
    end_day: str | None = None
    end: str | None = None
    status: str = "active"
    stage: str | None = None
    importance: str | None = None
    repeats: str = ""
    skip: tuple[str, ...] = ()

    def differs(self, other: Entry) -> set[str]:
        return {f.name for f in fields(self) if getattr(self, f.name) != getattr(other, f.name)}


@dataclass(frozen=True)
class State:
    items: Mapping[int, Entry] = field(default_factory=dict)
    facts: tuple[str, ...] = ()
    settings: Mapping[str, str] = field(default_factory=dict)

    def with_item(self, item_id: int, **changes: Any) -> State:
        return replace(self, items={**self.items, item_id: replace(self.items[item_id], **changes)})


def item_of(entry: Entry, tz: Any) -> Item:
    """The row a planned entry is inserted as."""
    start = None
    if entry.day:
        start = datetime.combine(date.fromisoformat(entry.day), time.fromisoformat(entry.time or "00:00"), tzinfo=tz)
    meta: dict[str, Any] = {"rrule": RULE + entry.repeats, "routine": True} if entry.repeats else {}
    return Item(type=ItemType(entry.type), title=entry.title, status=ItemStatus.ACTIVE, topic="summary",
                stage=entry.stage, start_at=start, all_day=bool(entry.day and not entry.time), meta=meta)


def entry_of(item: Item, tz: Any) -> Entry:
    start = item.start_at.astimezone(tz) if item.start_at else None
    end = item.end_at.astimezone(tz) if item.end_at else None
    timed = start is not None and not item.all_day
    return Entry(
        title=item.title, type=item.type.value, status=item.status.value, stage=item.stage,
        day=start.date().isoformat() if start else None, time=f"{start:%H:%M}" if start and timed else None,
        end_day=end.date().isoformat() if end and start and end.date() != start.date() else None,
        end=f"{end:%H:%M}" if end and timed else None,
        importance=item.meta.get("importance"), repeats=str(item.meta.get("rrule") or "").removeprefix(RULE),
        skip=tuple(item.meta.get("skip") or ()))


async def read(ctx: AppContext) -> State:
    rows = await ctx.db.fetchall("SELECT id FROM items ORDER BY id")
    items = {row["id"]: await ctx.items.get(row["id"]) for row in rows}
    return State(
        items={n: entry_of(item, ctx.clock.tz) for n, item in items.items() if item is not None},
        facts=tuple(str(f["text"]) for f in await ctx.kv.get("memory_facts") or ()),
        settings={key: str(await ctx.kv.get(key)) for key in SETTINGS_ALLOWED})


async def unjournaled(ctx: AppContext, before: State, after: State) -> list[int]:
    """Items that changed with no row in the journal: /undo could not take such a change back."""
    said = {row["item_id"] for row in await ctx.db.fetchall("SELECT DISTINCT item_id FROM journal")}
    return [n for n, entry in after.items.items() if before.items.get(n) != entry and n not in said]
