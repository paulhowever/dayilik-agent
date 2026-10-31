"""Full-text search over stored messages behind a small port (SQLite FTS5 now; Postgres tsvector later)."""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from planner.db import Database
from planner.topics import NO_LLM_ROLES

log = logging.getLogger(__name__)

_WORD_RE = re.compile(r"[0-9a-zа-яё]+\*?", re.I)
MAX_WORDS = 8


@dataclass(frozen=True)
class Found:
    chat_id: int
    msg_id: int
    thread_id: int | None
    topic: str
    date: datetime
    text: str


class TextSearch(Protocol):
    async def search(self, query: str, topics: Collection[str], *, start: datetime | None = None,
                     end: datetime | None = None, limit: int = 10) -> list[Found]: ...


def fts_query(query: str, *, any_word: bool = False) -> str:
    """The model's query as a safe FTS5 expression: words (a trailing * is a prefix), «A OR B» groups, every
    other character dropped. Words are quoted, so nothing in them is FTS syntax."""
    groups = []
    for part in re.split(r"\s+OR\s+|\|", query):
        words = [w for w in _WORD_RE.findall(part) if w.rstrip("*").upper() not in ("AND", "OR", "NOT")]
        terms = [f'"{w.rstrip("*").lower()}"' + ("*" if w.endswith("*") else "") for w in words[:MAX_WORDS]]
        if terms:
            groups.append(terms)
    if any_word:
        groups = [[t] for g in groups for t in g]
    exprs = [" ".join(g) if len(g) == 1 else "(" + " AND ".join(g) + ")" for g in groups]
    return " OR ".join(exprs)


class SqliteTextSearch:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def search(self, query: str, topics: Collection[str], *, start: datetime | None = None,
                     end: datetime | None = None, limit: int = 10) -> list[Found]:
        """Newest matches first, only in the given topics (docs never); all words first, then any of them."""
        allowed = [t for t in topics if t not in NO_LLM_ROLES]
        if not allowed:
            return []
        for any_word in (False, True):
            expr = fts_query(query, any_word=any_word)
            if not expr:
                return []
            found = await self._run(expr, allowed, start, end, limit)
            if found:
                return found
        return []

    async def _run(self, expr: str, topics: list[str], start: datetime | None, end: datetime | None,
                   limit: int) -> list[Found]:
        sql = (f"SELECT chat_id, msg_id, thread_id, topic, date, text, transcript FROM messages_fts"
               f" WHERE messages_fts MATCH ? AND topic IN ({', '.join('?' for _ in topics)})")
        params: list[object] = [expr, *topics]
        if start is not None:
            sql += " AND date >= ?"
            params.append(start.isoformat())
        if end is not None:
            sql += " AND date < ?"
            params.append(end.isoformat())
        sql += " ORDER BY date DESC LIMIT ?"
        params.append(limit)
        try:
            rows = await self.db.fetchall(sql, params)
        except sqlite3.OperationalError as exc:  # a query FTS5 still refuses: nothing found, not a crash
            log.warning("fts query refused: %s", exc)
            return []
        return [Found(int(r["chat_id"]), int(r["msg_id"]), r["thread_id"], str(r["topic"]),
                      datetime.fromisoformat(r["date"]), " ".join(str(r["text"] or r["transcript"] or "").split()))
                for r in rows]
