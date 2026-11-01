"""Keep the calendar equal to item state (reconcile), so accept, edit and undo share one code path.

Bookkeeping lives in meta under «calendar_*» keys and is written as a delta on the fresh row:
- calendar_hash: digest of the event last pushed, so an edit that does not change the event makes no call;
- calendar_pending / calendar_attempts / calendar_retry_at: a failed call is retried with a backoff from 5 minutes
  to 6 hours; after MAX_ATTEMPTS the item is calendar_failed and waits for its next edit;
- calendar_busy: digest of the item's «Занят» block in «Занятость» (cal/busy.py), absent when there is none.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from planner.cal.busy import BUSY_CALENDAR, build_busy_ics, busy_uid, wants_busy
from planner.cal.client import CalendarPort
from planner.cal.ical import build_ics, event_uid
from planner.clock import Clock
from planner.models import Item, ItemStatus, ItemType
from planner.repo.items import ItemsRepo
from planner.text.links import message_link

log = logging.getLogger(__name__)

RETRY_FIRST = timedelta(minutes=5)
RETRY_MAX = timedelta(hours=6)
MAX_ATTEMPTS = 10  # ≈ a day and a half of retries
SYNC_KEYS = ("calendar_hash", "calendar_pending", "calendar_attempts", "calendar_retry_at", "calendar_failed",
             "calendar_busy")
_HASH_NOW = datetime(2000, 1, 1)  # dtstamp for the digest: the event's content, not the moment it was built


def wants_event(item: Item) -> bool:
    return (
        item.start_at is not None
        and item.type != ItemType.NOTE
        and item.status in (ItemStatus.ACTIVE, ItemStatus.DONE)
        and not item.meta.get("no_calendar")
    )


def describe(item: Item) -> str:
    lines = []
    link = (message_link(item.source_chat_id, item.source_msg_id, item.source_thread_id)
            if item.source_chat_id and item.source_msg_id else None)
    if link:
        lines.append(link)
    if item.meta.get("description"):
        lines.append(str(item.meta["description"]))
    if item.topic:
        lines.append(f"#{item.topic}")
    return "\n".join(lines)


def retry_delay(attempts: int) -> timedelta:
    return min(RETRY_FIRST * 2 ** max(attempts - 1, 0), RETRY_MAX)


def keep_sync_meta(target: Item, current: Item) -> None:
    """An undo writes an old snapshot back: the calendar bookkeeping must stay the live one, or an old digest
    would make reconcile skip the push of the restored state."""
    for key in SYNC_KEYS:
        target.meta.pop(key, None)
        if key in current.meta:
            target.meta[key] = current.meta[key]


def _digest(*parts: str | None) -> str:
    return hashlib.sha1("\x00".join(p or "" for p in parts).encode()).hexdigest()[:16]


def _apply(meta: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
    out = dict(meta)
    for key, value in delta.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = value
    return out


_CLEAR = {"calendar_pending": None, "calendar_attempts": None, "calendar_retry_at": None, "calendar_failed": None}


class CalendarSync:
    def __init__(self, port: CalendarPort | None, items: ItemsRepo, clock: Clock,
                 busy_on: Callable[[], Awaitable[Any]] | None = None) -> None:
        self.port = port
        self.items = items
        self.clock = clock
        self.busy_on = busy_on  # the setting busy_calendar; None = no «Занятость» at all

    async def _busy(self, item: Item, *, wanted: bool) -> dict[str, Any]:
        """Put or remove the item's «Занят» block; the delta for meta.calendar_busy."""
        assert self.port is not None
        have = item.meta.get("calendar_busy")
        if wanted and wants_busy(item) and self.busy_on is not None and await self.busy_on():
            digest = _digest(build_busy_ics(item, now=_HASH_NOW))
            if digest != have:
                await self.port.put(busy_uid(item), build_busy_ics(item, now=self.clock.now()), BUSY_CALENDAR)
            return {"calendar_busy": digest}
        if have:
            await self.port.delete(busy_uid(item), BUSY_CALENDAR)
        return {"calendar_busy": None}

    @property
    def enabled(self) -> bool:
        return self.port is not None

    async def reconcile(self, item: Item) -> Item:
        """Push the item's state to the calendar. Failures mark the item for retry instead of raising."""
        return (await self._reconcile(item))[0]

    def _failure(self, item: Item) -> dict[str, Any]:
        attempts = int(item.meta.get("calendar_attempts") or 0) + 1
        if attempts >= MAX_ATTEMPTS:
            return {**_CLEAR, "calendar_failed": True, "calendar_hash": None}
        retry_at = self.clock.now() + retry_delay(attempts)
        return {"calendar_pending": True, "calendar_attempts": attempts, "calendar_retry_at": retry_at.isoformat(),
                "calendar_failed": None, "calendar_hash": None}

    async def _reconcile(self, item: Item) -> tuple[Item, bool]:
        """(the item as stored afterwards, whether the calendar call failed)."""
        if self.port is None:
            return item, False
        if item.id is not None:
            fresh = await self.items.get(item.id)  # never push or write back a stale snapshot
            if fresh is not None:
                item = fresh
        item = item.in_tz(self.clock.tz)
        calendar = item.meta.get("calendar")
        uid = item.calendar_uid
        failed = False
        ics = digest = None
        try:
            if wants_event(item):
                target = item.copy(calendar_uid=item.calendar_uid or event_uid(item))
                description = describe(item)
                ics = build_ics(target, description=description, now=self.clock.now())
                digest = _digest(build_ics(target, description=description, now=_HASH_NOW), calendar)
        except ValueError as exc:  # the item cannot become an event (a broken rrule): retrying will not help
            log.warning("calendar: item %s cannot be an event: %s", item.id, exc)
            delta: dict[str, Any] = {**_CLEAR, "calendar_failed": True, "calendar_hash": None}
        else:
            try:
                if ics is not None:
                    uid = item.calendar_uid or event_uid(item)  # kept on failure: the PUT may have landed
                    if item.calendar_uid != uid or item.meta.get("calendar_hash") != digest:
                        await self.port.put(uid, ics, calendar)
                    delta = {**_CLEAR, "calendar_hash": digest}
                else:
                    if item.calendar_uid:
                        await self.port.delete(item.calendar_uid, calendar)
                        uid = None
                    delta = {**_CLEAR, "calendar_hash": None}
                delta.update(await self._busy(item, wanted=ics is not None))
            except Exception as exc:  # noqa: BLE001 - network or server error: keep local state, retry later
                log.warning("calendar sync failed for item %s: %s", item.id, type(exc).__name__)
                failed = True
                delta = self._failure(item)
        if item.id is None:
            return item.copy(calendar_uid=uid, meta=_apply(item.meta, delta)), failed
        if uid == item.calendar_uid and _apply(item.meta, delta) == item.meta:
            return item, failed
        stored = await self.items.update_sync_fields(item.id, uid, delta, seen=item, keys=SYNC_KEYS)
        if stored is None:  # an edit landed during the call: what was pushed is already old, push again
            stale = {**_CLEAR, "calendar_hash": None, "calendar_pending": True}
            stored = await self.items.update_sync_fields(item.id, uid, stale, keys=SYNC_KEYS)
        return (stored or item.copy(calendar_uid=uid, meta=_apply(item.meta, delta))), failed

    async def retry_pending(self) -> int:
        """Retry items whose backoff has run out. The first failure ends the run: when iCloud is down, one
        call every 5 minutes is enough, the rest wait (and keep their attempts)."""
        done = 0
        now = self.clock.now()
        for item_id in await self.items.calendar_pending_ids():
            item = await self.items.get(item_id)
            if item is None:
                continue
            due = item.meta.get("calendar_retry_at")
            if due and datetime.fromisoformat(str(due)) > now:
                continue
            stored, failed = await self._reconcile(item)
            if failed:
                break
            if not stored.meta.get("calendar_pending"):
                done += 1
        return done

    async def refresh_busy(self) -> int:
        """Bring «Занятость» in line with the plan and the setting (switched off: every block goes). Hourly; only
        a difference costs a call, and the first failure ends the run. Returns the number of items changed."""
        if self.port is None:
            return 0
        now = self.clock.now()
        statuses = (ItemStatus.ACTIVE, ItemStatus.DONE)
        candidates: dict[int, Item] = {}
        for item in [*await self.items.query(statuses=statuses, start_from=now - timedelta(days=1)),
                     *await self.items.recurring(statuses), *await self.items.by_meta("calendar_busy", prefix="")]:
            if item.id is not None:
                candidates.setdefault(item.id, item)
        changed = 0
        for item_id, item in candidates.items():
            item = item.in_tz(self.clock.tz)
            try:
                delta = await self._busy(item, wanted=wants_event(item))
            except Exception as exc:  # noqa: BLE001 - iCloud down: the next run tries again
                log.warning("busy calendar: sync failed for item %s: %s", item_id, type(exc).__name__)
                break
            if _apply(item.meta, delta) != item.meta:
                await self.items.update_sync_fields(item_id, item.calendar_uid, delta, seen=item, keys=SYNC_KEYS)
                changed += 1
        return changed
