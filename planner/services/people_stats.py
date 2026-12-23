"""What the owner sees of the other people: numbers, never content.

On the fly: one person's counters over a window (his row: days, records, questions, tokens, money, errors, model
refusals, limits hit, the size of his base file) and which registered commands and buttons the people use. Once a
day (Access.daily, for yesterday): one row of people_daily in data/common.db with no uid, no name and no text, so the
history outlives /forget. joined and gone are the day's events, counted as they happen; people and the activity
numbers (GATED) are over the bases of those who had agreed by that day and are still here when it is written. A
GATED number is kept only as a total of at least FLOOR people (a zero is nobody's), else NULL; reading the rows
applies the floor again, so a later change of it or a hand-written row never shows one person. A person's base is
read in usage_events and llm_tokens only (tests/test_people_stats.py holds the list); common.db in users (the rows
already in memory) and people_daily."""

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
OTHER = "другое"  # a command or button prefix the code does not register: free text of a stranger
EVENTS = ("joined", "gone")  # counted into the day's row as they happen (common.db: nothing in the owner's base)

# USD per million tokens: (input, cache hit, output), from https://platform.claude.com/docs/en/about-claude/pricing
# (the Haiku 5.5 row is $0.10 / $0.01 / $0.50, a tenth of Haiku 4.5's, so on the page).
# Haiku 5.5 is the price of prompts up to 100k tokens (ours are far shorter). A cache write
# is not told apart in llm_tokens and goes at the input price (1.25x on the page). GigaChat has no USD price: it is
# off and billed in roubles from a prepaid pool, so its tokens count and cost 0.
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
    "allow", "board", "bug", "calendar", "calls", "classes", "coach", "day", "dd", "disallow", "dividends", "export",
    "forget", "funnel", "glossary", "gym",
    "gym_archive", "gym_plan", "help", "hide", "homework", "import", "itmo", "mail", "markets", "memory", "month",
    "mute", "myitmo", "pairs", "portfolio", "q", "review", "rhythm", "routines", "settings", "slots", "sounds",
    "sport", "start", "status", "study", "subj", "subjects", "tickets", "today", "topic", "topics", "undo", "unhide",
    "unmute", "users", "watch", "week", "what", "whoami", "why", "wishlist",
})
BUTTONS = frozenset({
    "acc", "c", "cap", "co", "forum", "gr", "help", "hw", "ia", "l", "m", "mail", "mem", "oc", "of", "p", "phr", "r",
    "rm",
    "st", "tk", "ud", "wiz",
})
GATED = ("active", "records", "questions", "tokens", "cost_microusd", "errors", "refused", "limit_hits")

SCHEMA = """
-- One row a day of everyone but the owner together: counts only, no uid, no name, no text.
-- joined, gone: the day's events; queued: requests waiting at the write; people: the bases read (agreed by that day,
-- still here); consent_replies: the open entry's, NULL until it exists; the rest (people_stats.GATED): a total
-- of at least 3 people or 0, else NULL.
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
        """The day's row; its joined and gone already counted (bump) stay as they are."""
        await self.db.apply_schema(SCHEMA)
        row = {"joined": 0, "gone": 0, **row}
        names = ", ".join(row)
        update = ", ".join(f"{n} = excluded.{n}" for n in row if n not in ("day", *EVENTS))
        await self.db.execute(f"INSERT INTO people_daily ({names}) VALUES ({', '.join('?' * len(row))})"
                              f" ON CONFLICT (day) DO UPDATE SET {update}", tuple(row.values()))

    async def bump(self, day: date, kind: str) -> None:
        """One more `kind` event (joined, gone) on the day: a count, no id."""
        if kind not in EVENTS:
            raise ValueError(kind)
        await self.db.apply_schema(SCHEMA)
        await self.db.execute("INSERT INTO people_daily (day, people, joined, gone, queued) VALUES (?, 0, ?, ?, 0)"
                              f" ON CONFLICT (day) DO UPDATE SET {kind} = {kind} + 1",
                              (day.isoformat(), int(kind == "joined"), int(kind == "gone")))

    async def rows(self) -> list[dict[str, object]]:
        """The rows with the floor applied again: fewer than FLOOR people read, or 1..FLOOR-1 of them active, and
        no activity number of that day is shown."""
        await self.db.apply_schema(SCHEMA)
        found = [dict(r) for r in await self.db.fetchall("SELECT * FROM people_daily ORDER BY day")]
        for row in found:
            active = row["active"]
            if int(row["people"] or 0) < FLOOR or (isinstance(active, int) and 0 < active < FLOOR):
                row.update(dict.fromkeys(GATED))
        return found


async def _count(acc: Access, kind: str) -> None:
    """One more of today's `kind` event (joined, gone), no id kept; a failure is a log line, never his step."""
    try:
        await PeopleDaily(acc.repo.db).bump(acc.main.clock.today(), kind)
    except Exception:
        log.warning("people %s not counted", kind, exc_info=True)


async def note_joined(acc: Access) -> None:
    """He pressed «Согласен»."""
    await _count(acc, "joined")


async def note_gone(acc: Access, uid: int) -> None:
    """A live person leaves (/forget, revoked, 90 days of silence)."""
    try:
        live = acc.tenants.get(uid) is not None
    except Exception:  # noqa: BLE001 - the registry is going away: the count is a bonus, his exit is not
        live = False
    if live:
        await _count(acc, "gone")


def _total(values: list[int]) -> int | None:
    """A sum of at least FLOOR people's numbers, or 0 when nobody has one; else None (it would be them)."""
    givers = sum(1 for v in values if v)
    return sum(values) if givers == 0 or givers >= FLOOR else None


async def write_day(acc: Access, day: date) -> None:
    """The day's row of people_daily; a failure is a log line, never the daily job's."""
    try:
        stamp = day.isoformat()
        read: list[Counters] = []
        for ctx in [c for c in acc.tenants.contexts() if c is not acc.main]:
            user = acc.users.get(ctx.owner.id or 0)
            if user is None or not user.consent_at or user.consent_at[:10] > stamp:
                continue  # came after that day: not one of its people
            try:
                read.append(await person(ctx, day, day))
            except Exception:  # his base closed meanwhile: the day goes without him
                log.warning("people_daily: one base not read", exc_info=True)
        row: dict[str, object] = {
            "day": stamp, "people": len(read),
            "queued": sum(1 for u in acc.users.values() if u.status == "pending"),
            "consent_replies": None,
        }
        enough = len(read) >= FLOOR
        columns = {"active": [1 if c.days else 0 for c in read],
                   **{name: [getattr(c, name) for c in read] for name in GATED if name != "active"}}
        row.update({name: _total(values) if enough else None for name, values in columns.items()})
        await PeopleDaily(acc.repo.db).write(row)
    except Exception:
        log.exception("people_daily for %s not written", day)
