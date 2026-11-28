"""Incoming messages, their edit history and last known segmentation."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from planner.db import Database
from planner.models import IncomingMessage
from planner.text.segment import Segment


def text_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


class MessagesRepo:
    def __init__(self, db: Database, keeps_raw: Callable[[], Awaitable[bool]] | None = None) -> None:
        self.db = db
        # Whether this person's raw text is kept at all (services/rights.keeps_raw_text); None: always
        self._keeps_raw = keeps_raw

    async def upsert(self, msg: IncomingMessage, *, source: str = "live", store_text: bool = True) -> None:
        """store_text=False for no-LLM topics (docs): only times and hashes are kept. Another person's text and
        transcript are never kept: every writer comes here, the photos and albums too, and
        an empty row is not indexed (the search triggers, migrations.MESSAGES_FTS)."""
        raw = self._keeps_raw is None or await self._keeps_raw()
        text = msg.text if store_text and raw else None
        transcript = msg.transcript if raw else None
        await self.db.execute(
            "INSERT INTO messages (chat_id, msg_id, thread_id, topic, date, edited_date, kind, text_hash,"
            " transcript, text, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (chat_id, msg_id) DO UPDATE SET edited_date = excluded.edited_date,"
            " text_hash = excluded.text_hash, text = excluded.text, topic = excluded.topic,"
            " transcript = COALESCE(excluded.transcript, messages.transcript)",
            (
                msg.chat_id, msg.msg_id, msg.thread_id, msg.topic, msg.date.isoformat(),
                msg.edited_date.isoformat() if msg.edited_date else None, msg.kind,
                text_hash(msg.text), transcript, text, source,
            ),
        )
        if msg.edited_date is not None:
            await self.add_edit(msg.chat_id, msg.msg_id, msg.edited_date)

    async def get(self, chat_id: int, msg_id: int) -> dict[str, Any] | None:
        row = await self.db.fetchone("SELECT * FROM messages WHERE chat_id = ? AND msg_id = ?", (chat_id, msg_id))
        return dict(row) if row else None

    async def add_edit(self, chat_id: int, msg_id: int, edited_date: datetime) -> None:
        await self.db.execute(
            "INSERT OR IGNORE INTO message_edits (chat_id, msg_id, edited_date) VALUES (?, ?, ?)",
            (chat_id, msg_id, edited_date.isoformat()),
        )

    async def segments(self, chat_id: int, msg_id: int) -> list[Segment]:
        rows = await self.db.fetchall(
            "SELECT * FROM segments WHERE chat_id = ? AND msg_id = ? ORDER BY idx", (chat_id, msg_id)
        )
        return [
            Segment(
                idx=r["idx"], text=r["text"], hash=r["line_hash"],
                day=int(r["day"]) if r["day"] is not None else None,
                context=r["context"], struck=bool(r["struck"]), heading=bool(r["heading"]),
            )
            for r in rows
        ]

    async def replace_segments(self, chat_id: int, msg_id: int, segments: list[Segment]) -> None:
        async with self.db.transaction():
            await self.db.execute("DELETE FROM segments WHERE chat_id = ? AND msg_id = ?", (chat_id, msg_id))
            await self.db.executemany(
                "INSERT INTO segments (chat_id, msg_id, idx, line_hash, text, context, day, struck, heading)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (chat_id, msg_id, s.idx, s.hash, s.text, s.context,
                     str(s.day) if s.day is not None else None, int(s.struck), int(s.heading))
                    for s in segments
                ],
            )
