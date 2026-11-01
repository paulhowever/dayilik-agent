"""The «бот» chat's dialog memory (assistant_turns): what was said, read back as context and pruned by age."""

from __future__ import annotations

from datetime import datetime

from planner.clock import Clock
from planner.db import Database


class TurnsRepo:
    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock

    async def add(self, chat_id: int, thread_id: int | None, role: str, text: str) -> None:
        await self.db.execute(
            "INSERT INTO assistant_turns (chat_id, thread_id, role, text, created_at) VALUES (?, ?, ?, ?, ?)",
            (chat_id, thread_id, role, text, self.clock.now().isoformat()),
        )

    async def recent(self, chat_id: int, thread_id: int | None, since: datetime, limit: int) -> list[tuple[str, str]]:
        """(role, text) of the last `limit` turns of one dialog since `since`, oldest first."""
        rows = await self.db.fetchall(
            "SELECT role, text FROM assistant_turns WHERE chat_id = ? AND thread_id IS ? AND created_at >= ?"
            " ORDER BY id DESC LIMIT ?", (chat_id, thread_id, since.isoformat(), limit),
        )
        return [(r[0], r[1]) for r in reversed(rows)]

    async def asked_since(self, chat_id: int, since: datetime) -> int:
        n = await self.db.fetchval(
            "SELECT COUNT(*) FROM assistant_turns WHERE chat_id = ? AND role = 'user' AND created_at >= ?",
            (chat_id, since.isoformat()),
        )
        return int(n or 0)

    async def prune(self, keep_chats: tuple[int, ...], others_before: datetime, all_before: datetime) -> int:
        """Delete the turns of chats outside keep_chats older than others_before, and every turn older than
        all_before; returns how many went."""
        marks = ",".join("?" * len(keep_chats)) or "NULL"
        where = f"assistant_turns WHERE (chat_id NOT IN ({marks}) AND created_at < ?) OR created_at < ?"
        params = (*keep_chats, others_before.isoformat(), all_before.isoformat())
        n = await self.db.fetchval(f"SELECT COUNT(*) FROM {where}", params)
        await self.db.execute(f"DELETE FROM {where}", params)
        return int(n or 0)
