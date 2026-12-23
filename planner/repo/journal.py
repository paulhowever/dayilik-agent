"""Journal: every bot-visible change to an item, grouped per user action, for audit and undo."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from planner.clock import Clock
from planner.db import Database


@dataclass
class JournalEntry:
    id: int
    ts: str
    group_id: str
    action: str
    item_id: int | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    actor: str
    undone: bool


def _entry(row: object) -> JournalEntry:
    r = dict(row)  # type: ignore[call-overload]
    return JournalEntry(
        id=r["id"], ts=r["ts"], group_id=r["group_id"], action=r["action"], item_id=r["item_id"],
        before=json.loads(r["before"]) if r["before"] else None,
        after=json.loads(r["after"]) if r["after"] else None,
        actor=r["actor"], undone=bool(r["undone"]),
    )


_WRITTEN: ContextVar[list[tuple[JournalRepo, int]] | None] = ContextVar("journal_written", default=None)


@contextmanager
def written() -> Iterator[list[tuple[JournalRepo, int]]]:
    """Inside: (journal, id) of the rows added: ids are one base's, and a message may write into another person's.
    A trace reads them back: a rolled back row is not there."""
    ids: list[tuple[JournalRepo, int]] = []
    token = _WRITTEN.set(ids)
    try:
        yield ids
    finally:
        _WRITTEN.reset(token)


class JournalRepo:
    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock

    async def add(
        self,
        group_id: str,
        action: str,
        item_id: int | None,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
        actor: str = "user",
    ) -> int:
        row_id = await self.db.execute(
            "INSERT INTO journal (ts, group_id, action, item_id, before, after, actor) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                self.clock.now().isoformat(), group_id, action, item_id,
                json.dumps(before, ensure_ascii=False) if before is not None else None,
                json.dumps(after, ensure_ascii=False) if after is not None else None,
                actor,
            ),
        )
        if (ids := _WRITTEN.get()) is not None:
            ids.append((self, row_id))
        return row_id

    async def rows(self, ids: list[int]) -> list[JournalEntry]:
        marks = ", ".join("?" for _ in ids)
        rows = await self.db.fetchall(f"SELECT * FROM journal WHERE id IN ({marks}) ORDER BY id", tuple(ids))
        return [_entry(r) for r in rows]

    async def last_group(self, item_id: int | None = None) -> str | None:
        """Latest group that can still be undone, optionally one that touched the given item. A plain /undo is
        about the owner's last action: background jobs («job:» groups — syncs, dedupe, rollover) are skipped."""
        if item_id is None:
            row = await self.db.fetchone(
                "SELECT group_id FROM journal WHERE undone = 0 AND action != 'undo' AND group_id NOT LIKE 'job:%'"
                " ORDER BY id DESC LIMIT 1"
            )
        else:
            row = await self.db.fetchone(
                "SELECT group_id FROM journal WHERE undone = 0 AND action != 'undo' AND item_id = ?"
                " ORDER BY id DESC LIMIT 1",
                (item_id,),
            )
        return row[0] if row else None

    async def entries(self, group_id: str) -> list[JournalEntry]:
        rows = await self.db.fetchall("SELECT * FROM journal WHERE group_id = ? ORDER BY id", (group_id,))
        return [_entry(r) for r in rows]

    async def for_item(self, item_id: int) -> list[JournalEntry]:
        rows = await self.db.fetchall("SELECT * FROM journal WHERE item_id = ? ORDER BY id", (item_id,))
        return [_entry(r) for r in rows]

    async def mark_undone_entries(self, entry_ids: list[int]) -> None:
        await self.db.executemany("UPDATE journal SET undone = 1 WHERE id = ?", [(i,) for i in entry_ids])
