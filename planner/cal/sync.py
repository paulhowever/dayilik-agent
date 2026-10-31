
from __future__ import annotations

import logging

from planner.cal.client import CalendarPort
from planner.cal.ical import build_ics, event_uid
from planner.clock import Clock
from planner.models import Item, ItemStatus, ItemType
from planner.repo.items import ItemsRepo
from planner.text.links import message_link

log = logging.getLogger(__name__)


def wants_event(item: Item) -> bool:
    return (
        item.start_at is not None
        and item.type != ItemType.NOTE
        and item.status in (ItemStatus.ACTIVE, ItemStatus.DONE)
        and not item.meta.get("no_calendar")
    )


def describe(item: Item) -> str:
    lines = []
    if item.source_chat_id and item.source_msg_id:
        lines.append(message_link(item.source_chat_id, item.source_msg_id, item.source_thread_id))
    if item.meta.get("description"):
        lines.append(str(item.meta["description"]))
    if item.topic:
        lines.append(f"#{item.topic}")
    return "\n".join(lines)


class CalendarSync:
    def __init__(self, port: CalendarPort | None, items: ItemsRepo, clock: Clock) -> None:
        self.port = port
        self.items = items
        self.clock = clock

    @property
    def enabled(self) -> bool:
        return self.port is not None

    async def reconcile(self, item: Item) -> Item:
        """Push the item's state to the calendar. Failures mark the item for retry instead of raising."""
        if self.port is None:
            return item
        if item.id is not None:
            fresh = await self.items.get(item.id)  # never push or write back a stale snapshot
            if fresh is not None:
                item = fresh
        item = item.in_tz(self.clock.tz)
        updated = item.copy()
        try:
            if wants_event(item):
                uid = item.calendar_uid or event_uid(item)
                updated.calendar_uid = uid
                await self.port.put(uid, build_ics(updated, description=describe(item), now=self.clock.now()),
                                    item.meta.get("calendar"))
            elif item.calendar_uid:
                await self.port.delete(item.calendar_uid, item.meta.get("calendar"))
                updated.calendar_uid = None
            updated.meta.pop("calendar_pending", None)
        except Exception as exc:  # noqa: BLE001 - network or server error: keep local state, retry later
            log.warning("calendar sync failed for item %s: %s", item.id, type(exc).__name__)
            updated.meta["calendar_pending"] = True
        if item.id is not None and (updated.calendar_uid != item.calendar_uid or updated.meta != item.meta):
            await self.items.update_sync_fields(item.id, updated.calendar_uid, updated.meta)
        return updated

    async def retry_pending(self) -> int:
        rows = await self.items.db.fetchall("SELECT id FROM items WHERE meta LIKE '%\"calendar_pending\": true%'")
        done = 0
        for row in rows:
            item = await self.items.get(row[0])
            if item is not None and not (await self.reconcile(item)).meta.get("calendar_pending"):
                done += 1
        return done
