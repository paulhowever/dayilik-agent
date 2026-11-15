"""Items: one row per planner entry (event, deadline, task, note)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from planner.clock import Clock
from planner.db import Database
from planner.models import Item, ItemStatus, ItemType

_COLUMNS = (
    "uid", "type", "title", "topic", "subject", "stage", "start_at", "end_at", "all_day", "status",
    "source_chat_id", "source_msg_id", "source_thread_id", "source_line_hash", "calendar_uid", "meta",
)

def _plan_view(item: Item, own: set[str]) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    """The item without its calendar bookkeeping: what a calendar push is made from."""
    row = {k: v for k, v in item.to_row().items() if k not in ("calendar_uid", "meta")}
    meta = {k: v for k, v in item.meta.items() if k not in own}
    return row, meta, item.updated_at.isoformat() if item.updated_at else None


_RRULE = "COALESCE(json_extract(meta, '$.rrule'), '')"  # a series: meta.rrule set and not empty


class ItemsRepo:
    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock

    def _load(self, row: object) -> Item:
        # Stored offsets are fixed (+03:00); a real zone keeps iCloud TZIDs valid ("Europe/Moscow").
        return Item.from_row(row).in_tz(self.clock.tz)

    async def update_sync_fields(self, item_id: int, calendar_uid: str | None, delta: dict[str, Any], *,
                                 keys: Iterable[str], seen: Item | None = None) -> Item | None:
        """Calendar bookkeeping only, so a slow CalDAV call never overwrites newer user edits: calendar_uid and
        the meta keys in delta (None = remove) are written on the fresh row, the rest of it stays as it is.
        seen: the state the call pushed; when the row changed since (outside calendar_uid and `keys`), nothing
        is written and None comes back, so the caller can mark the newer state for another push."""
        own = set(keys) | set(delta)
        async with self.db.transaction():
            row = await self.db.fetchone("SELECT * FROM items WHERE id = ?", (item_id,))
            if row is None:
                return None
            current = self._load(row)
            if seen is not None and _plan_view(current, own) != _plan_view(seen, own):
                return None
            meta = dict(current.meta)
            for key, value in delta.items():
                if value is None:
                    meta.pop(key, None)
                else:
                    meta[key] = value
            await self.db.execute(
                "UPDATE items SET calendar_uid = ?, meta = ? WHERE id = ?",
                (calendar_uid, json.dumps(meta, ensure_ascii=False, sort_keys=True), item_id),
            )
        return current.copy(calendar_uid=calendar_uid, meta=meta)

    async def insert(self, item: Item) -> Item:
        now = self.clock.now()
        row = item.to_row()
        cols = ", ".join(_COLUMNS)
        marks = ", ".join("?" for _ in _COLUMNS)
        item_id = await self.db.execute(
            f"INSERT INTO items ({cols}, created_at, updated_at) VALUES ({marks}, ?, ?)",
            [row[c] for c in _COLUMNS] + [now.isoformat(), now.isoformat()],
        )
        return item.copy(id=item_id, created_at=now, updated_at=now)

    async def update(self, item: Item) -> Item:
        if item.id is None:
            raise ValueError("update() needs an item with id")
        now = self.clock.now()
        row = item.to_row()
        sets = ", ".join(f"{c} = ?" for c in _COLUMNS)
        await self.db.execute(
            f"UPDATE items SET {sets}, updated_at = ? WHERE id = ?",
            [row[c] for c in _COLUMNS] + [now.isoformat(), item.id],
        )
        return item.copy(updated_at=now)

    async def restore(self, item: Item) -> Item:
        """Write a journal snapshot back, re-creating the row if it is gone."""
        if item.id is not None and await self.get(item.id) is not None:
            return await self.update(item)
        now = self.clock.now()
        row = item.to_row()
        cols = ", ".join(_COLUMNS)
        marks = ", ".join("?" for _ in _COLUMNS)
        created = (item.created_at or now).isoformat()
        item_id = await self.db.execute(
            f"INSERT INTO items (id, {cols}, created_at, updated_at) VALUES (?, {marks}, ?, ?)",
            [item.id] + [row[c] for c in _COLUMNS] + [created, now.isoformat()],
        )
        return item.copy(id=item_id, updated_at=now)

    async def get(self, item_id: int) -> Item | None:
        row = await self.db.fetchone("SELECT * FROM items WHERE id = ?", (item_id,))
        return self._load(row) if row else None

    async def by_source(self, chat_id: int, msg_id: int) -> list[Item]:
        rows = await self.db.fetchall(
            "SELECT * FROM items WHERE source_chat_id = ? AND source_msg_id = ? ORDER BY id",
            (chat_id, msg_id),
        )
        return [self._load(r) for r in rows]

    async def by_line(self, chat_id: int, msg_id: int, line_hash: str) -> list[Item]:
        rows = await self.db.fetchall(
            "SELECT * FROM items WHERE source_chat_id = ? AND source_msg_id = ? AND source_line_hash = ?"
            " ORDER BY id",
            (chat_id, msg_id, line_hash),
        )
        return [self._load(r) for r in rows]

    async def query(
        self,
        *,
        statuses: Iterable[ItemStatus] | None = None,
        types: Iterable[ItemType] | None = None,
        topic: str | None = None,
        start_from: datetime | None = None,
        start_before: datetime | None = None,
        undated: bool | None = None,
        recurring: bool | None = None,
    ) -> list[Item]:
        """Filter items. start_* bounds compare on start_at (ISO strings sort correctly in one TZ).
        recurring: True only series (meta.rrule), False no series."""
        where: list[str] = []
        params: list[object] = []
        if statuses is not None:
            sts = [s.value for s in statuses]
            where.append(f"status IN ({', '.join('?' for _ in sts)})")
            params += sts
        if types is not None:
            tps = [t.value for t in types]
            where.append(f"type IN ({', '.join('?' for _ in tps)})")
            params += tps
        if topic is not None:
            where.append("topic = ?")
            params.append(topic)
        if start_from is not None:
            where.append("start_at >= ?")
            params.append(start_from.isoformat())
        if start_before is not None:
            where.append("start_at < ?")
            params.append(start_before.isoformat())
        if undated is True:
            where.append("start_at IS NULL")
        elif undated is False:
            where.append("start_at IS NOT NULL")
        if recurring is not None:
            where.append(f"{_RRULE} {'!=' if recurring else '='} ''")
        sql = "SELECT * FROM items"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY start_at IS NULL, start_at, id"
        rows = await self.db.fetchall(sql, params)
        return [self._load(r) for r in rows]

    async def recurring(
        self, statuses: Iterable[ItemStatus] = (ItemStatus.ACTIVE,), *, types: Iterable[ItemType] | None = None,
        topic: str | None = None,
    ) -> list[Item]:
        return await self.query(statuses=statuses, types=types, topic=topic, recurring=True)

    async def by_meta(self, key: str, *, prefix: str) -> list[Item]:
        """Items whose meta[key] is a string starting with prefix (e.g. source = espn:…), any status.
        json_extract, not LIKE on the stored text: the JSON layout (spaces, key order) may change."""
        rows = await self.db.fetchall(
            "SELECT * FROM items WHERE substr(json_extract(meta, ?), 1, ?) = ? ORDER BY id",
            (f"$.{key}", len(prefix), prefix))
        return [self._load(r) for r in rows]

    async def calendar_pending_ids(self) -> list[int]:
        """Items whose calendar write failed and waits for a retry (meta.calendar_pending = true)."""
        rows = await self.db.fetchall("SELECT id FROM items WHERE json_extract(meta, '$.calendar_pending') = 1")
        return [int(r["id"]) for r in rows]

    async def calendar_failed_count(self) -> int:
        """Items the calendar gave up on (meta.calendar_failed): shown in /help until their next edit."""
        return int(await self.db.fetchval(
            "SELECT COUNT(*) FROM items WHERE json_extract(meta, '$.calendar_failed') = 1") or 0)

    async def open_items(self, topic: str | None = None) -> list[Item]:
        return await self.query(statuses=[ItemStatus.PROPOSED, ItemStatus.ACTIVE], topic=topic)

    async def day_plan_count(self, day: str) -> int:
        """Items planned for an ISO day: those the day's plan events point at (closed, rolled, dropped) plus the
        live non-note items starting that day, each counted once."""
        rows = await self.db.fetchall(
            "SELECT item_id FROM plan_events WHERE planned_for = ? AND item_id IS NOT NULL"
            " AND kind IN ('day_closed', 'rolled_over', 'dropped')"
            " UNION SELECT id FROM items WHERE status IN ('active', 'done') AND type != 'note'"
            " AND substr(start_at, 1, 10) = ?",
            (day, day),
        )
        return len(rows)

    async def rolled_over_topics(self, since: str, *, at_least: int = 3) -> list[tuple[str | None, int]]:
        """(topic, rollovers) since a timestamp, topics rolled at_least times or more, the most rolled first."""
        rows = await self.db.fetchall(
            "SELECT i.topic, COUNT(*) AS n FROM plan_events e JOIN items i ON i.id = e.item_id"
            " WHERE e.kind = 'rolled_over' AND e.ts >= ? GROUP BY i.topic HAVING COUNT(*) >= ? ORDER BY n DESC",
            (since, at_least),
        )
        return [(r[0], int(r[1])) for r in rows]

    async def gym_planned_count(self, start: str, end: str) -> int:
        """Live gym events and tasks starting in [start, end)."""
        return int(await self.db.fetchval(
            "SELECT COUNT(*) FROM items WHERE topic = 'gym' AND status IN ('active', 'done')"
            " AND type IN ('event', 'task') AND start_at >= ? AND start_at < ?",
            (start, end),
        ) or 0)

    async def event_rows(self, start: str, end: str) -> list[Any]:
        """Plan events with their item's topic and start, [start, end) by event time, oldest first."""
        return await self.db.fetchall(
            "SELECT e.ts, e.kind, e.item_id, e.planned_for, i.topic, i.start_at AS item_start"
            " FROM plan_events e LEFT JOIN items i ON i.id = e.item_id WHERE e.ts >= ? AND e.ts < ? ORDER BY e.ts",
            (start, end),
        )

    async def live_rows(self, start: str, end: str) -> list[Any]:
        """Live (active or done) items starting in [start, end): the columns the rhythm frames need."""
        return await self.db.fetchall(
            "SELECT id, type, topic, start_at, end_at, all_day FROM items"
            " WHERE status IN ('active', 'done') AND start_at >= ? AND start_at < ?",
            (start, end),
        )

    async def recent_note_rows(self, since: str, limit: int) -> list[Any]:
        """Note items created since a timestamp, newest first, as (NULL topic, date, text)."""
        return await self.db.fetchall(
            "SELECT NULL AS topic, created_at AS date, title AS text FROM items WHERE type = 'note'"
            " AND status IN ('proposed', 'active') AND created_at >= ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (since, limit),
        )


def export_rows(con: sqlite3.Connection) -> list[tuple[Any, ...]]:
    """Every item but the dropped, dated first: (title, topic, start_at, all_day, status). For a plain connection
    to a base that is not open as a Database (a person's export)."""
    return con.execute("SELECT title, topic, start_at, all_day, status FROM items WHERE status != 'dropped' "
                       "ORDER BY start_at IS NULL, start_at, id").fetchall()
