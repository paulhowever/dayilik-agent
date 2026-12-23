"""Schema migrations: each one runs once per database, in a transaction, recorded in schema_migrations.

The schema itself is still CREATE ... IF NOT EXISTS (schema.sql, the features' SCHEMA strings): a new TABLE may
go there. Anything that changes an EXISTING table (a column, an index on a new column, a data fix) goes into a
migration, because CREATE IF NOT EXISTS never touches a table that is already there: the column would exist in
tests and silently not in a deployed base, and an index on it would fail the start.

Owners: "core" (CORE_MIGRATIONS, run by Database.connect) and each feature (Feature.migrations(), run before its
on_startup). The first core entry is the schema that predates the migrations, so an existing database is adopted as is.
Helpers are idempotent: a fresh database already has the new column from the schema, an existing one gets it here.
"""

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
    task TEXT NOT NULL DEFAULT '',
    prompt INTEGER NOT NULL DEFAULT 0,
    completion INTEGER NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, model, task)
);"""

# Full-text search over the stored messages (history questions). docs is never indexed; the bot keeps no docs
# text anyway. The triggers follow every write of messages (an upsert fires the update one); the last statement
# indexes what is already there, once.
MESSAGES_FTS = """CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    text, transcript, topic UNINDEXED, date UNINDEXED, chat_id UNINDEXED, msg_id UNINDEXED, thread_id UNINDEXED,
    tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS messages_fts_insert AFTER INSERT ON messages
WHEN new.topic IS NOT 'docs' AND (new.text IS NOT NULL OR new.transcript IS NOT NULL) BEGIN
    INSERT INTO messages_fts (rowid, text, transcript, topic, date, chat_id, msg_id, thread_id)
    VALUES (new.id, COALESCE(new.text, ''), COALESCE(new.transcript, ''), new.topic, new.date, new.chat_id,
            new.msg_id, new.thread_id);
END;
CREATE TRIGGER IF NOT EXISTS messages_fts_update AFTER UPDATE ON messages BEGIN
    DELETE FROM messages_fts WHERE rowid = old.id;
    INSERT INTO messages_fts (rowid, text, transcript, topic, date, chat_id, msg_id, thread_id)
    SELECT new.id, COALESCE(new.text, ''), COALESCE(new.transcript, ''), new.topic, new.date, new.chat_id,
           new.msg_id, new.thread_id
    WHERE new.topic IS NOT 'docs' AND (new.text IS NOT NULL OR new.transcript IS NOT NULL);
END;
CREATE TRIGGER IF NOT EXISTS messages_fts_delete AFTER DELETE ON messages BEGIN
    DELETE FROM messages_fts WHERE rowid = old.id;
END;
INSERT INTO messages_fts (rowid, text, transcript, topic, date, chat_id, msg_id, thread_id)
SELECT id, COALESCE(text, ''), COALESCE(transcript, ''), topic, date, chat_id, msg_id, thread_id FROM messages
WHERE topic IS NOT 'docs' AND (text IS NOT NULL OR transcript IS NOT NULL)
AND id NOT IN (SELECT rowid FROM messages_fts);"""

# Data of removed features, dropped: the docs file index, the weekly draft replies, the
# «Неделя» board and the auto-add cards offer settings.
DROP_REMOVED = """DROP TABLE IF EXISTS docs_index;
DROP TABLE IF EXISTS proactive_drafts;
DELETE FROM settings WHERE key IN ('auto_categories', 'auto_offered', 'week_board', 'week_pin_msg_id');"""

# Lines of the owner's plan the parser had filed under a hidden topic (they vanish from
# the board and the assistant) go back to the topic of the message they were written in.
PLAN_TOPICS = """UPDATE items SET topic = (SELECT m.topic FROM messages m
                         WHERE m.chat_id = items.source_chat_id AND m.msg_id = items.source_msg_id)
WHERE topic IN ('docs', 'reminds', 'yt', 'eng', 'lve', 'check_list', 'bot', 'private', 'feed')
AND (SELECT m.topic FROM messages m WHERE m.chat_id = items.source_chat_id AND m.msg_id = items.source_msg_id)
    IN ('summary', 'itmo', 'gym', 'work', 'it', 'fam', 'me');"""

# Obsidian pages the owner's Mac sends to data/vault (white list only): the index the vault
# tool searches. The files are the truth; repo/vault.py re-reads the ones whose mtime changed.
VAULT_PAGES = """CREATE VIRTUAL TABLE IF NOT EXISTS vault_pages USING fts5(
    title, aliases, body, path UNINDEXED, kind UNINDEXED, updated UNINDEXED, mtime UNINDEXED,
    tokenize = 'unicode61 remove_diacritics 2'
);"""


async def _llm_tokens_precached(db: Database) -> None:
    """The prompt tokens GigaChat served from its context cache (X-Session-ID), to see what the cache saves."""
    await add_column(db, "llm_tokens", "precached", "INTEGER NOT NULL DEFAULT 0")


async def _reminders_item_id(db: Database) -> None:
    """A reminder set by a press on an item's receipt knows that item: its title is no key."""
    await add_column(db, "reminders", "item_id", "INTEGER")


CORE_MIGRATIONS: list[Migration] = [
    ("0001_schema", Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")),
    ("0002_plan_events_group_id", _plan_events_group_id),
    ("0003_state_prefix", _state_prefix),
    ("0004_llm_tokens", LLM_TOKENS),  # tokens per day, model and task, as the provider reports them
    ("0005_messages_fts", MESSAGES_FTS),
    ("0006_drop_removed", DROP_REMOVED),
    ("0007_plan_topics", PLAN_TOPICS),
    ("0008_vault_pages", VAULT_PAGES),
    ("0009_llm_tokens_precached", _llm_tokens_precached),
    ("0010_reminders_item_id", _reminders_item_id),
]
