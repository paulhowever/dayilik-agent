"""Small core tables: glossary, LLM usage, pending inputs, mutes, plan events."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from planner.clock import Clock
from planner.db import Database
from planner.models import PlanEventKind


class GlossaryRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def all(self) -> dict[str, str]:
        rows = await self.db.fetchall("SELECT short, full FROM glossary ORDER BY short")
        return {r[0]: r[1] for r in rows}

    async def moving(self) -> dict[str, str]:
        """The rows an abbreviation in a summary line may move an item into itmo by: not a source's other names
        («сайт» of a course site names the subject inside itmo, «обновить сайт» stays where it is)."""
        rows = await self.db.fetchall("SELECT short, full FROM glossary WHERE source != 'source' ORDER BY short")
        return {r[0]: r[1] for r in rows}

    async def upsert_source(self, entries: dict[str, str]) -> None:
        """The other names his sources give his subjects (source = 'source'), all of them: those gone are dropped;
        a row he wrote, pinned or that was seeded is never taken over."""
        kept = sorted(k.lower() for k in entries)
        where = f" AND short NOT IN ({', '.join('?' * len(kept))})" if kept else ""
        await self.db.execute(f"DELETE FROM glossary WHERE source = 'source'{where}", tuple(kept))
        await self.db.executemany(
            "INSERT INTO glossary (short, full, source) VALUES (?, ?, 'source')"
            " ON CONFLICT (short) DO UPDATE SET full = excluded.full WHERE glossary.source = 'source'",
            [(k.lower(), v) for k, v in entries.items()],
        )

    async def upsert_many(self, entries: dict[str, str], source: str) -> None:
        await self.db.executemany(
            "INSERT INTO glossary (short, full, source) VALUES (?, ?, ?)"
            " ON CONFLICT (short) DO UPDATE SET full = excluded.full, source = excluded.source",
            [(k.lower(), v, source) for k, v in entries.items()],
        )

    async def seed(self, entries: dict[str, str], *, refresh: bool = False) -> None:
        """A row where the short has none; refresh: a seeded row (source = 'seed') takes the new value too, a row he
        wrote or pinned himself stays."""
        conflict = " ON CONFLICT (short) DO UPDATE SET full = excluded.full WHERE glossary.source = 'seed'" if refresh \
            else " ON CONFLICT (short) DO NOTHING"
        await self.db.executemany(
            "INSERT INTO glossary (short, full, source) VALUES (?, ?, 'seed')" + conflict,
            [(k.lower(), v) for k, v in entries.items()],
        )

    async def drop_seed(self, keep: Iterable[str] = ()) -> None:
        """The seeded rows only (source = 'seed'), but those in keep: a row the person wrote or pinned himself has
        another source."""
        kept = sorted(k.lower() for k in keep)
        where = f" AND short NOT IN ({', '.join('?' * len(kept))})" if kept else ""
        await self.db.execute(f"DELETE FROM glossary WHERE source = 'seed'{where}", tuple(kept))


class UsageRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def incr(self, day: date, provider: str) -> int:
        await self.db.execute(
            "INSERT INTO llm_usage (day, provider, calls) VALUES (?, ?, 1)"
            " ON CONFLICT (day, provider) DO UPDATE SET calls = calls + 1",
            (day.isoformat(), provider),
        )
        return await self.get(day, provider)

    async def get(self, day: date, provider: str) -> int:
        value = await self.db.fetchval(
            "SELECT calls FROM llm_usage WHERE day = ? AND provider = ?", (day.isoformat(), provider)
        )
        return int(value or 0)

    async def add_tokens(self, day: date, model: str, prompt: int, completion: int, task: str = "",
                         precached: int = 0) -> None:
        """precached: the part of prompt GigaChat took from its context cache (X-Session-ID)."""
        await self.db.execute(
            "INSERT INTO llm_tokens (day, model, task, prompt, completion, calls, precached)"
            " VALUES (?, ?, ?, ?, ?, 1, ?)"
            " ON CONFLICT (day, model, task) DO UPDATE SET prompt = prompt + excluded.prompt,"
            " completion = completion + excluded.completion, calls = calls + 1,"
            " precached = precached + excluded.precached",
            (day.isoformat(), model, task, prompt, completion, precached),
        )

    async def task_tokens(self, day: date, *tasks: str, fresh: bool = False) -> int:
        """Tokens (prompt + completion) the given tasks spent that day, over every model. fresh: without the part
        of the prompt GigaChat took from its context cache (the groupmates' chat: one snapshot, many questions)."""
        marks = ", ".join("?" for _ in tasks)
        prompt = "prompt - precached" if fresh else "prompt"
        value = await self.db.fetchval(
            f"SELECT SUM({prompt} + completion) FROM llm_tokens WHERE day = ? AND task IN ({marks})",
            (day.isoformat(), *tasks),
        )
        return int(value or 0)

    async def tokens_between(self, start: date, end: date) -> dict[str, tuple[int, int]]:
        """(prompt, completion) tokens per model over the days start..end inclusive."""
        rows = await self.db.fetchall(
            "SELECT model, SUM(prompt), SUM(completion) FROM llm_tokens WHERE day BETWEEN ? AND ?"
            " GROUP BY model ORDER BY SUM(prompt) + SUM(completion) DESC", (start.isoformat(), end.isoformat()),
        )
        return {r[0]: (int(r[1] or 0), int(r[2] or 0)) for r in rows}

    async def precached_between(self, start: date, end: date) -> dict[str, int]:
        """Prompt tokens served from the context cache per model over the days start..end inclusive."""
        rows = await self.db.fetchall(
            "SELECT model, SUM(precached) FROM llm_tokens WHERE day BETWEEN ? AND ? GROUP BY model",
            (start.isoformat(), end.isoformat()),
        )
        return {r[0]: int(r[1] or 0) for r in rows}

    async def calls_on(self, day: date) -> dict[str, int]:
        rows = await self.db.fetchall("SELECT provider, calls FROM llm_usage WHERE day = ?", (day.isoformat(),))
        return {r[0]: int(r[1]) for r in rows}


@dataclass
class PendingInput:
    id: int
    chat_id: int
    prompt_msg_id: int
    kind: str
    item_id: int | None
    payload: dict[str, Any]


class PendingRepo:
    """Bot prompts that wait for a typed reply ("напиши время")."""

    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock

    async def add(
        self, chat_id: int, prompt_msg_id: int, kind: str, item_id: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        await self.db.execute(
            "INSERT OR REPLACE INTO pending_inputs (chat_id, prompt_msg_id, kind, item_id, payload, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (chat_id, prompt_msg_id, kind, item_id, json.dumps(payload or {}, ensure_ascii=False),
             self.clock.now().isoformat()),
        )

    async def get(self, chat_id: int, prompt_msg_id: int) -> PendingInput | None:
        row = await self.db.fetchone(
            "SELECT * FROM pending_inputs WHERE chat_id = ? AND prompt_msg_id = ?", (chat_id, prompt_msg_id)
        )
        if row is None:
            return None
        return PendingInput(row["id"], row["chat_id"], row["prompt_msg_id"], row["kind"], row["item_id"],
                            json.loads(row["payload"]))

    async def delete(self, pending_id: int) -> None:
        await self.db.execute("DELETE FROM pending_inputs WHERE id = ?", (pending_id,))


class MutesRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def mute(self, topic: str, until: datetime | None) -> None:
        await self.db.execute(
            "INSERT INTO mutes (topic, until) VALUES (?, ?) ON CONFLICT (topic) DO UPDATE SET until = excluded.until",
            (topic, until.isoformat() if until else None),
        )

    async def unmute(self, topic: str) -> None:
        await self.db.execute("DELETE FROM mutes WHERE topic = ?", (topic,))

    async def is_muted(self, topic: str, now: datetime) -> bool:
        row = await self.db.fetchone("SELECT until FROM mutes WHERE topic = ?", (topic,))
        if row is None:
            return False
        return row[0] is None or datetime.fromisoformat(row[0]) > now


class PlanEventsRepo:
    """Plan-vs-fact facts for the Rhythm module."""

    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock

    async def add(
        self, kind: PlanEventKind, item_id: int | None, planned_for: date | None = None,
        meta: dict[str, Any] | None = None, *, group_id: str | None = None,
    ) -> int:
        return await self.db.execute(
            "INSERT INTO plan_events (ts, kind, item_id, planned_for, meta, group_id) VALUES (?, ?, ?, ?, ?, ?)",
            (self.clock.now().isoformat(), PlanEventKind(kind).value, item_id,
             planned_for.isoformat() if planned_for else None, json.dumps(meta or {}, ensure_ascii=False), group_id),
        )

    async def forget_group(self, group_id: str, item_id: int | None = None) -> None:
        """Take back the facts an undone action group wrote (only one item's, when item_id is given)."""
        sql, params = "DELETE FROM plan_events WHERE group_id = ?", [group_id]
        if item_id is not None:
            sql, params = sql + " AND item_id = ?", [group_id, item_id]
        await self.db.execute(sql, params)

    async def forget_last(self, kind: PlanEventKind, item_id: int) -> None:
        await self.db.execute(
            "DELETE FROM plan_events WHERE id = (SELECT MAX(id) FROM plan_events WHERE kind = ? AND item_id = ?)",
            (PlanEventKind(kind).value, item_id))

    async def since(self, since: datetime) -> list[dict[str, Any]]:
        rows = await self.db.fetchall(
            "SELECT * FROM plan_events WHERE ts >= ? ORDER BY ts", (since.isoformat(),)
        )
        return [dict(r) for r in rows]
