
from __future__ import annotations

import logging
import sqlite3
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.db import Database

log = logging.getLogger(__name__)

Step = str | Callable[["Database"], Awaitable[None]]
Migration = tuple[str, Step]

TABLE = """CREATE TABLE IF NOT EXISTS schema_migrations (
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (owner, name)
);"""


def statements(sql: str) -> list[str]:
    """Split a script into statements (executescript would COMMIT the migration's transaction)."""
    found: list[str] = []
    buf = ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip().strip(";").strip():
                found.append(buf.strip())
            buf = ""
    if buf.strip():
        found.append(buf.strip())
    return found


async def columns(db: Database, table: str) -> set[str]:
    return {r["name"] for r in await db.fetchall(f"PRAGMA table_info({table})")}


async def add_column(db: Database, table: str, column: str, decl: str) -> None:
    if column not in await columns(db, table):
        await db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


async def migrate(db: Database, owner: str, migrations: list[Migration]) -> list[str]:
    """Apply the owner's migrations not applied yet, in order. Returns the names applied now."""
    await db.apply_schema(TABLE)
    done = {r["name"] for r in await db.fetchall("SELECT name FROM schema_migrations WHERE owner = ?", (owner,))}
    applied: list[str] = []
    for name, step in migrations:
        if name in done:
            continue
        async with db.transaction():
            if isinstance(step, str):
                for statement in statements(step):
                    await db.execute(statement)
            else:
                await step(db)
            await db.execute("INSERT INTO schema_migrations (owner, name) VALUES (?, ?)", (owner, name))
        applied.append(name)
        log.info("migration %s/%s applied", owner, name)
    return applied


# --- core -----------------------------------------------------------------------------------------

async def _plan_events_group_id(db: Database) -> None:
    """Facts carry the action group that wrote them, so /undo can take them back."""
    await add_column(db, "plan_events", "group_id", "TEXT")
    await db.execute("CREATE INDEX IF NOT EXISTS plan_events_group ON plan_events (group_id)")


STATE_KEYS = ("praise_week", "praise_last", "praise_sound_last", "budget_notice_day", "dedupe_v1_done",
              "myitmo_status", "myitmo_auth_block")


async def _state_prefix(db: Database) -> None:
    """The bot's own bookkeeping leaves the settings namespace (/settings lists only real settings)."""
    for key in STATE_KEYS:
        await db.execute("UPDATE OR REPLACE settings SET key = ? WHERE key = ?", (f"state:{key}", key))
    await db.execute("UPDATE OR REPLACE settings SET key = 'state:' || key WHERE substr(key, 1, 9) = 'job_fail:'")


LLM_TOKENS = """CREATE TABLE IF NOT EXISTS llm_tokens (
    day TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt INTEGER NOT NULL DEFAULT 0,
    completion INTEGER NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, model)
);"""

CORE_MIGRATIONS: list[Migration] = [
    ("0001_schema", Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")),
    ("0002_plan_events_group_id", _plan_events_group_id),
    ("0003_state_prefix", _state_prefix),
    ("0004_llm_tokens", LLM_TOKENS),
]
