
from __future__ import annotations

import logging
import os
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

from planner.services.metrics import ACTIONS

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.db import Database
    from planner.services.access import Access

log = logging.getLogger(__name__)

FLOOR = 3  # fewer people than this: a total is them, so it is not shown or kept
OTHER = "другое"
GONE = "state:people_gone"

PRICES: dict[str, tuple[float, float, float]] = {
    "claude-haiku-5-5": (0.10, 0.01, 0.50),
    "claude-haiku-4-5": (1.0, 0.10, 5.0),
    "claude-sonnet-5-5": (2.0, 0.10, 10.0),
    "claude-opus-5-5": (4.0, 0.20, 20.0),
    "claude-fable-5-2": (8.0, 0.20, 40.0),
}

# The commands and button prefixes the code registers (tests/test_people_stats.py checks them against the
# handlers): anything else a person typed or a client sent is OTHER, never shown by its name.
COMMANDS = frozenset({
    "board", "bug", "classes", "coach", "day", "dd", "dividends", "export", "forget", "funnel", "glossary", "gym",
    "gym_archive", "gym_plan", "help", "hide", "homework", "import", "itmo", "mail", "markets", "memory", "month",
    "mute", "myitmo", "pairs", "portfolio", "q", "review", "rhythm", "routines", "settings", "slots", "sounds",
    "sport", "start", "status", "study", "subj", "subjects", "tickets", "today", "topic", "topics", "undo", "unhide",
    "unmute", "users", "watch", "week", "what", "whoami", "wishlist",
})
BUTTONS = frozenset({
    "acc", "c", "cap", "co", "gr", "help", "hw", "ia", "l", "m", "mail", "mem", "oc", "of", "p", "r", "rm", "st",
    "tk", "ud", "wiz",
})
GATED = ("active", "records", "questions", "tokens", "cost_microusd", "errors", "refused", "limit_hits")

SCHEMA = """
-- One row a day of everyone but the owner together: counts only, no uid, no name, no text.
-- people: those whose bases were read; joined, gone, queued: always; consent_replies: the open entry's (S2), NULL
-- until it exists; the rest (people_stats.GATED) only when people >= 3, else NULL.
CREATE TABLE IF NOT EXISTS people_daily (
    day             TEXT PRIMARY KEY,
    people          INTEGER NOT NULL,
    joined          INTEGER NOT NULL,
    gone            INTEGER NOT NULL,
    queued          INTEGER NOT NULL,
    consent_replies INTEGER,
    active          INTEGER,
    records         INTEGER,
    questions       INTEGER,
    tokens          INTEGER,
    cost_microusd   INTEGER,
    errors          INTEGER,
    refused         INTEGER,
    limit_hits      INTEGER
);
"""


@dataclass(frozen=True)
class Counters:
    days: int  # days with his own action (metrics.ACTIONS)
    records: int
    questions: int
    tokens: int
    cost_microusd: int
    errors: int
    refused: int  # model:refused
    limit_hits: int  # limit:*
    base_bytes: int


def cost_microusd(model: str, prompt: int, completion: int, precached: int) -> int:
    """A price per million tokens is micro-dollars per token; the model's id behind a gateway or with a date
    suffix is matched by its longest known start."""
    name = model.rsplit("/", 1)[-1].lower()
    known = [key for key in PRICES if name.startswith(key)]
    if not known:
        return 0
    fresh_in, hit, out = PRICES[max(known, key=len)]
    return round(max(prompt - precached, 0) * fresh_in + precached * hit + completion * out)


def _span(start: date, end: date) -> tuple[str, str]:
    return start.isoformat(), (end + timedelta(days=1)).isoformat()


def _size(db: Database) -> int:
    try:
        return os.path.getsize(db.path) if db.path != ":memory:" else 0
    except OSError:
        return 0


async def person(ctx: AppContext, start: date, end: date) -> Counters:
    """His counters over the days start..end inclusive, from his own base."""
    since, until = _span(start, end)
    rows = await ctx.db.fetchall(
        "SELECT kind, key, COUNT(*) AS n FROM usage_events WHERE at >= ? AND at < ? GROUP BY kind, key",
        (since, until))
    n: Counter[str] = Counter()
    for r in rows:
        n[r["kind"]] += r["n"]
        n[f"{r['kind']}:{r['key']}"] += r["n"]
    marks = ",".join("?" * len(ACTIONS))
    days = await ctx.db.fetchval(
        f"SELECT COUNT(DISTINCT substr(at, 1, 10)) FROM usage_events WHERE at >= ? AND at < ? AND kind IN ({marks})",
        (since, until, *ACTIONS))
    spent = await ctx.db.fetchall(
        "SELECT model, SUM(prompt) AS p, SUM(completion) AS c, SUM(precached) AS h FROM llm_tokens"
        " WHERE day >= ? AND day <= ? GROUP BY model", (start.isoformat(), end.isoformat()))
    return Counters(
        days=int(days or 0), records=n["capture:recorded"], questions=n["assistant:question"],
        tokens=sum(int(r["p"] or 0) + int(r["c"] or 0) for r in spent),
        cost_microusd=sum(cost_microusd(r["model"], int(r["p"] or 0), int(r["c"] or 0), int(r["h"] or 0))
                          for r in spent),
        errors=n["error"], refused=n["model:refused"], limit_hits=n["limit"], base_bytes=_size(ctx.db))


def shown(kind: str, key: str) -> str:
    """A command or button by its registered name; anything else is OTHER."""
    known = COMMANDS if kind == "command" else BUTTONS
    return f"{kind}:{key}" if key in known else OTHER


async def features(people: list[AppContext], start: date, end: date) -> dict[str, int]:
    """How many people used each command and button over the days, by registered name; a name fewer than FLOOR
    people used is left out (OTHER too)."""
    since, until = _span(start, end)
    used: Counter[str] = Counter()
    for ctx in people:
        rows = await ctx.db.fetchall(
            "SELECT DISTINCT kind, key FROM usage_events WHERE at >= ? AND at < ? AND kind IN ('command', 'button')",
            (since, until))
        used.update({shown(r["kind"], r["key"]) for r in rows})
    return {name: n for name, n in used.most_common() if n >= FLOOR}


class PeopleDaily:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def write(self, row: dict[str, object]) -> None:
        await self.db.apply_schema(SCHEMA)
        names = ", ".join(row)
        await self.db.execute(f"INSERT OR REPLACE INTO people_daily ({names}) VALUES ({', '.join('?' * len(row))})",
                              tuple(row.values()))

    async def rows(self) -> list[dict[str, object]]:
        await self.db.apply_schema(SCHEMA)
        return [dict(r) for r in await self.db.fetchall("SELECT * FROM people_daily ORDER BY day")]


async def note_gone(acc: Access, uid: int) -> None:
    try:
        if acc.tenants.get(uid) is None:
            return
        today = acc.main.clock.today()
        raw = await acc.main.kv.get(GONE)
        counts = {d: int(n) for d, n in raw.items() if d >= (today - timedelta(days=7)).isoformat()} \
            if isinstance(raw, dict) else {}
        counts[today.isoformat()] = counts.get(today.isoformat(), 0) + 1
        await acc.main.kv.set(GONE, counts)
    except Exception:
        log.warning("people_gone not counted", exc_info=True)


async def write_day(acc: Access, day: date) -> None:
    try:
        read: list[Counters] = []
        for ctx in [c for c in acc.tenants.contexts() if c is not acc.main]:
            try:
                read.append(await person(ctx, day, day))
            except Exception:  # his base closed meanwhile: the day goes without him
                log.warning("people_daily: one base not read", exc_info=True)
        raw = await acc.main.kv.get(GONE)
        stamp = day.isoformat()
        row: dict[str, object] = {
            "day": stamp, "people": len(read),
            "joined": sum(1 for u in acc.users.values() if (u.consent_at or "")[:10] == stamp),
            "gone": int(raw.get(stamp, 0)) if isinstance(raw, dict) else 0,
            "queued": sum(1 for u in acc.users.values() if u.status == "pending"),
            "consent_replies": None,
        }
        gated = len(read) >= FLOOR
        totals = {"active": sum(1 for c in read if c.days), **{
            name: sum(getattr(c, name) for c in read) for name in GATED if name != "active"}}
        row.update({name: totals[name] if gated else None for name in GATED})
        await PeopleDaily(acc.repo.db).write(row)
    except Exception:
        log.exception("people_daily for %s not written", day)
