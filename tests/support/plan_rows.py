"""Rows of a plan written straight into the base: items and what happened to them."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from planner.models import Item, ItemStatus, ItemType

MSK = ZoneInfo("Europe/Moscow")


def at(y: int, m: int, d: int, h: int = 12, mi: int = 0) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=MSK)


async def add_item(ctx, *, topic: str, type: str = "task", start: datetime | None = None,
                   end: datetime | None = None, all_day: bool = False, status: str = "active") -> int:
    item = Item(type=ItemType(type), title="пункт", status=ItemStatus(status), topic=topic, start_at=start,
                end_at=end, all_day=all_day)
    return (await ctx.items.insert(item)).id


async def add_event(ctx, kind: str, item_id: int | None, ts: datetime, planned_for: date | None = None) -> None:
    await ctx.db.execute(
        "INSERT INTO plan_events (ts, kind, item_id, planned_for, meta) VALUES (?, ?, ?, ?, '{}')",
        (ts.isoformat(), kind, item_id, planned_for.isoformat() if planned_for else None),
    )
