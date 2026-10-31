
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from planner.db import Database

SCHEMA = """
-- Proactive messages with item buttons (deadlines, evening review); re-rendered after each answer.
CREATE TABLE IF NOT EXISTS proactive_prompts (
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    day TEXT NOT NULL,
    header TEXT NOT NULL,
    footer TEXT NOT NULL DEFAULT '',
    mood INTEGER,
    created_at TEXT NOT NULL,
    PRIMARY KEY (chat_id, msg_id)
);

-- One row per item line in a prompt. kind: evening | stuck | deadline.
CREATE TABLE IF NOT EXISTS proactive_offers (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    day TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    pos INTEGER NOT NULL,
    line TEXT NOT NULL,
    answer TEXT,
    note TEXT,
    resolved INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS proactive_offers_msg ON proactive_offers (chat_id, msg_id);
CREATE INDEX IF NOT EXISTS proactive_offers_item ON proactive_offers (item_id);

-- "Завтра" / "+3 дн" on a deadline reminder: remind on that day regardless of offsets.
CREATE TABLE IF NOT EXISTS proactive_snoozes (
    item_id INTEGER NOT NULL,
    remind_on TEXT NOT NULL,
    PRIMARY KEY (item_id, remind_on)
);

-- Items the evening review moved without an answer (once); asked = the follow-up question was sent.
CREATE TABLE IF NOT EXISTS proactive_autoroll (
    item_id INTEGER PRIMARY KEY,
    rolled_on TEXT NOT NULL,
    asked INTEGER NOT NULL DEFAULT 0
);

-- Weekly drafts: segment hashes of the draft text mapped to the items each line came from.
CREATE TABLE IF NOT EXISTS proactive_drafts (
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    monday TEXT NOT NULL,
    entries TEXT NOT NULL,
    PRIMARY KEY (chat_id, msg_id)
);
"""


@dataclass
class Offer:
    item_id: int
    kind: str  # evening | check | routine | stuck | deadline
    line: str  # HTML, without the number
    answer: str | None = None
    note: str | None = None


@dataclass
class Prompt:
    """A message with per-item buttons. mood: None = no mood row, 0 = asked, 1..5 = answered."""

    kind: str
    day: date
    header: str
    offers: list[Offer] = field(default_factory=list)
    footer: str = ""
    mood: int | None = None


async def save_prompt(db: Database, chat_id: int, msg_id: int, prompt: Prompt, now: datetime) -> None:
    async with db.transaction():
        await db.execute(
            "INSERT OR REPLACE INTO proactive_prompts (chat_id, msg_id, kind, day, header, footer, mood, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (chat_id, msg_id, prompt.kind, prompt.day.isoformat(), prompt.header, prompt.footer, prompt.mood,
             now.isoformat()),
        )
        await db.executemany(
            "INSERT INTO proactive_offers (chat_id, msg_id, kind, day, item_id, pos, line)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(chat_id, msg_id, o.kind, prompt.day.isoformat(), o.item_id, pos, o.line)
             for pos, o in enumerate(prompt.offers)],
        )


async def load_prompt(db: Database, chat_id: int, msg_id: int) -> Prompt | None:
    row = await db.fetchone("SELECT * FROM proactive_prompts WHERE chat_id = ? AND msg_id = ?", (chat_id, msg_id))
    if row is None:
        return None
    offers = await db.fetchall(
        "SELECT * FROM proactive_offers WHERE chat_id = ? AND msg_id = ? ORDER BY pos", (chat_id, msg_id)
    )
    return Prompt(
        kind=row["kind"], day=date.fromisoformat(row["day"]), header=row["header"], footer=row["footer"],
        mood=row["mood"],
        offers=[Offer(r["item_id"], r["kind"], r["line"], r["answer"], r["note"]) for r in offers],
    )


async def find_offer(db: Database, chat_id: int, msg_id: int, item_id: int) -> Offer | None:
    r = await db.fetchone(
        "SELECT * FROM proactive_offers WHERE chat_id = ? AND msg_id = ? AND item_id = ?", (chat_id, msg_id, item_id)
    )
    return Offer(r["item_id"], r["kind"], r["line"], r["answer"], r["note"]) if r else None


async def answer(db: Database, chat_id: int, msg_id: int | None, item_id: int, value: str, note: str) -> None:
    """Record an answer: the line in that message changes, every open offer of the item counts as answered."""
    async with db.transaction():
        if msg_id is not None:
            await db.execute(
                "UPDATE proactive_offers SET answer = ?, note = ? WHERE chat_id = ? AND msg_id = ? AND item_id = ?",
                (value, note, chat_id, msg_id, item_id),
            )
        await db.execute("UPDATE proactive_offers SET resolved = 1 WHERE item_id = ?", (item_id,))
        await db.execute("DELETE FROM proactive_autoroll WHERE item_id = ?", (item_id,))


async def set_mood(db: Database, chat_id: int, msg_id: int, score: int) -> None:
    await db.execute(
        "UPDATE proactive_prompts SET mood = ? WHERE chat_id = ? AND msg_id = ?", (score, chat_id, msg_id)
    )


async def save_day_score(db: Database, day: date, score: int, now: datetime) -> None:
    await db.execute(
        "INSERT OR REPLACE INTO day_scores (day, score, ts) VALUES (?, ?, ?)", (day.isoformat(), score, now.isoformat())
    )


# --- evening review follow-up ------------------------------------------------------------------

async def unanswered_before(db: Database, day: date) -> list[int]:
    """Items offered in an evening review before `day` that got no answer (and were not processed yet)."""
    rows = await db.fetchall(
        "SELECT DISTINCT item_id FROM proactive_offers WHERE kind IN ('evening', 'stuck') AND answer IS NULL"
        " AND resolved = 0 AND day < ? ORDER BY item_id",
        (day.isoformat(),),
    )
    return [r[0] for r in rows]


async def resolve_before(db: Database, item_id: int, day: date) -> None:
    await db.execute(
        "UPDATE proactive_offers SET resolved = 1 WHERE item_id = ? AND day < ?", (item_id, day.isoformat())
    )


async def autorolled(db: Database, item_id: int) -> bool:
    return await db.fetchone("SELECT 1 FROM proactive_autoroll WHERE item_id = ?", (item_id,)) is not None


async def mark_autorolled(db: Database, item_id: int, day: date) -> None:
    await db.execute(
        "INSERT OR REPLACE INTO proactive_autoroll (item_id, rolled_on, asked) VALUES (?, ?, 0)",
        (item_id, day.isoformat()),
    )


async def not_asked_autorolled(db: Database) -> list[int]:
    rows = await db.fetchall("SELECT item_id FROM proactive_autoroll WHERE asked = 0 ORDER BY item_id")
    return [r[0] for r in rows]


async def mark_asked(db: Database, item_ids: list[int]) -> None:
    await db.executemany("UPDATE proactive_autoroll SET asked = 1 WHERE item_id = ?", [(i,) for i in item_ids])


async def clear_autoroll(db: Database, item_id: int) -> None:
    await db.execute("DELETE FROM proactive_autoroll WHERE item_id = ?", (item_id,))


# --- deadline snoozes ----------------------------------------------------------------------------

async def add_snooze(db: Database, item_id: int, remind_on: date) -> None:
    await db.execute(
        "INSERT OR IGNORE INTO proactive_snoozes (item_id, remind_on) VALUES (?, ?)", (item_id, remind_on.isoformat())
    )


async def snoozed_on(db: Database, day: date) -> set[int]:
    rows = await db.fetchall("SELECT item_id FROM proactive_snoozes WHERE remind_on = ?", (day.isoformat(),))
    return {r[0] for r in rows}


async def purge_snoozes(db: Database, before: date) -> None:
    await db.execute("DELETE FROM proactive_snoozes WHERE remind_on < ?", (before.isoformat(),))



@dataclass
class StoredDraft:
    monday: date
    entries: list[dict[str, Any]]


async def save_draft(db: Database, chat_id: int, msg_id: int, monday: date, entries: list[dict[str, Any]]) -> None:
    await db.execute(
        "INSERT OR REPLACE INTO proactive_drafts (chat_id, msg_id, monday, entries) VALUES (?, ?, ?, ?)",
        (chat_id, msg_id, monday.isoformat(), json.dumps(entries, ensure_ascii=False)),
    )


async def load_draft(db: Database, chat_id: int, msg_id: int) -> StoredDraft | None:
    row = await db.fetchone(
        "SELECT monday, entries FROM proactive_drafts WHERE chat_id = ? AND msg_id = ?", (chat_id, msg_id)
    )
    if row is None:
        return None
    return StoredDraft(date.fromisoformat(row[0]), json.loads(row[1]))
