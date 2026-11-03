"""Usage metrics of one person: what he used and how often, in his own base (the table usage_events).

An event is a kind and a short word (command:dd, button:c, capture:recorded, brief:morning, error:keyerror): no
message text, no ids, nothing personal. Everything goes through Metrics.note: the middleware notes commands and
buttons (bot/usage.py), the services and jobs note the rest. A write that fails is logged and lost: a metric is
never worth the person's message. Kept 90 days (services/housekeeping), read in /status."""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.clock import Clock
    from planner.db import Database

log = logging.getLogger(__name__)

KEEP = timedelta(days=90)
WINDOW = 7  # days in the /status line
PILOT = 14  # days in a guest's line of /users
ACTIONS = ("capture", "command", "button", "assistant")  # the person's own doing; brief and error are jobs
TOP = 5

_WORD = re.compile(r"[^a-z0-9_]")


def word(text: str) -> str:
    """A kind or a key: lower-case letters, digits and underscores, at most 32 of them."""
    return _WORD.sub("", text.lower())[:32]


class Metrics:
    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock

    async def note(self, kind: str, key: str = "") -> None:
        try:
            await self.db.execute("INSERT INTO usage_events (at, kind, key) VALUES (?, ?, ?)",
                                  (self.clock.now().isoformat(), word(kind), word(key)))
        except Exception:
            log.warning("usage event %s:%s not written", kind, key, exc_info=True)

    async def counts(self, days: int = WINDOW) -> dict[tuple[str, str], int]:
        since = (self.clock.now() - timedelta(days=days)).isoformat()
        rows = await self.db.fetchall(
            "SELECT kind, key, COUNT(*) AS n FROM usage_events WHERE at >= ? GROUP BY kind, key"
            " ORDER BY n DESC, kind, key", (since,))
        return {(r["kind"], r["key"]): int(r["n"]) for r in rows}

    async def status_lines(self, days: int = WINDOW) -> list[str]:
        """The top events and the share of corrections («Не то» and /undo) among the records; none without events."""
        counts = await self.counts(days)
        if not counts:
            return []
        top = " · ".join(f"{kind}:{key} {n}" if key else f"{kind} {n}" for (kind, key), n in list(counts.items())[:TOP])
        lines = [f"Использование за {days} дней: {top}"]
        wrong, undo = counts.get(("capture", "wrong"), 0), counts.get(("command", "undo"), 0)
        recorded = counts.get(("capture", "recorded"), 0)
        if wrong or undo:
            of = f"{wrong + undo} из {recorded} записей ({round(100 * (wrong + undo) / recorded)}%)" if recorded \
                else f"{wrong + undo} (записей нет)"
            lines.append(f"Исправления: {of} — «Не то» {wrong}, /undo {undo}")
        return lines

    async def guest_line(self, days: int = PILOT) -> str:
        since = (self.clock.now() - timedelta(days=days)).isoformat()
        marks = ",".join("?" * len(ACTIONS))
        row = await self.db.fetchone(
            f"SELECT COUNT(DISTINCT substr(at, 1, 10)) AS n FROM usage_events WHERE at >= ? AND kind IN ({marks})",
            (since, *ACTIONS))
        active = int(row["n"]) if row else 0
        if not active:
            return ""
        counts = await self.counts(days)
        fixes = counts.get(("capture", "wrong"), 0) + counts.get(("command", "undo"), 0)
        return (f"за {days} дн.: дней с делом {active}, записей {counts.get(('capture', 'recorded'), 0)}, "
                f"…{fixes}…{counts.get(('assistant', 'question'), 0)}")
