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

class Database:
    def __init__(self, path: str, *, core: bool = True) -> None:
        self.path = path
        self.core = core  # a person's planner base (the core schema and migrations); False: data/common.db
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        # The task that owns this database's open transaction. One variable per database: inside
        # A.transaction(), B.transaction() must still BEGIN and take B's lock. Tasks spawned inside a
        # transaction inherit the variable, but they are different tasks, so they wait for the lock
        # instead of writing into someone else's tx.
        self._tx_owner: contextvars.ContextVar[asyncio.Task | None] = contextvars.ContextVar(
            f"planner_db_tx_owner_{id(self)}", default=None
        )

    def _owns_tx(self) -> bool:
        owner = self._tx_owner.get()
        return owner is not None and owner is asyncio.current_task()

    async def connect(self) -> None:
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path, isolation_level=None)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.execute("PRAGMA busy_timeout=5000")
        if not self.core:
            return
        await self.apply_schema(CORE_SCHEMA.read_text(encoding="utf-8"))
        from planner.migrations import CORE_MIGRATIONS, migrate

        await migrate(self, "core", CORE_MIGRATIONS)

    async def secure_delete(self) -> None:
        """What is deleted or overwritten is zeroed in the file at once, not left in free pages and backups (another
        person's base). Per connection; it costs a write of each freed page, small at a
        person's size."""
        async with self._guard():
            await self.conn.execute("PRAGMA secure_delete = ON")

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
        if self._owns_tx():
            yield
            return
        async with self._lock:
            yield

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """Atomic block. Nested calls join the outer transaction."""
        if self._owns_tx():
            yield
            return
        async with self._lock:
            token = self._tx_owner.set(asyncio.current_task())
            try:
                await self.conn.execute("BEGIN IMMEDIATE")
                try:
                    yield
                    # In the try: a COMMIT that fails (a deferred foreign key, a full disk) rolls back too, or the
                    # connection stays inside a transaction and every later BEGIN fails.
                    await self.conn.execute("COMMIT")
                except BaseException:
                    if self.conn.in_transaction:  # already gone: a failing ROLLBACK must not hide the real error
                        await self.conn.execute("ROLLBACK")
                    raise
            finally:
                self._tx_owner.reset(token)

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
