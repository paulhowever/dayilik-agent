"""Thin async SQLite wrapper with serialized access and nestable transactions."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite

CORE_SCHEMA = Path(__file__).with_name("schema.sql")

_tx_owner: contextvars.ContextVar[asyncio.Task | None] = contextvars.ContextVar("planner_db_tx_owner", default=None)


def _owns_tx() -> bool:
    owner = _tx_owner.get()
    return owner is not None and owner is asyncio.current_task()


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path, isolation_level=None)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.execute("PRAGMA busy_timeout=5000")
        await self.apply_schema(CORE_SCHEMA.read_text(encoding="utf-8"))
        from planner.migrations import CORE_MIGRATIONS, migrate

        await migrate(self, "core", CORE_MIGRATIONS)

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    async def apply_schema(self, sql: str) -> None:
        """Idempotent DDL (CREATE ... IF NOT EXISTS). Features call this on startup."""
        async with self._guard():
            await self.conn.executescript(sql)

    @asynccontextmanager
    async def _guard(self) -> AsyncIterator[None]:
        if _owns_tx():
            yield
            return
        async with self._lock:
            yield

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """Atomic block. Nested calls join the outer transaction."""
        if _owns_tx():
            yield
            return
        async with self._lock:
            token = _tx_owner.set(asyncio.current_task())
            try:
                await self.conn.execute("BEGIN IMMEDIATE")
                try:
                    yield
                except BaseException:
                    await self.conn.execute("ROLLBACK")
                    raise
                else:
                    await self.conn.execute("COMMIT")
            finally:
                _tx_owner.reset(token)

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run a write statement; returns lastrowid."""
        async with self._guard():
            cur = await self.conn.execute(sql, params)
            rowid = cur.lastrowid or 0
            await cur.close()
            return rowid

    async def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        async with self._guard():
            await self.conn.executemany(sql, rows)

    async def fetchone(self, sql: str, params: Sequence[Any] = ()) -> aiosqlite.Row | None:
        async with self._guard():
            cur = await self.conn.execute(sql, params)
            row = await cur.fetchone()
            await cur.close()
            return row

    async def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[aiosqlite.Row]:
        async with self._guard():
            cur = await self.conn.execute(sql, params)
            rows = await cur.fetchall()
            await cur.close()
            return list(rows)

    async def fetchval(self, sql: str, params: Sequence[Any] = ()) -> Any:
        row = await self.fetchone(sql, params)
        return None if row is None else row[0]
