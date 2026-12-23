"""Usage metrics of one person: what he used and how often, in his own base (the table usage_events).

An event is a kind and a short word (command:dd, button:c, capture:recorded, brief:morning, error:keyerror): no
message text, no ids, nothing personal. Everything goes through Metrics.note: the middleware notes commands and
buttons (bot/usage.py), the services and jobs note the rest. A write that fails is logged and lost: a metric is
never worth the person's message. Kept 90 days (services/housekeeping), read in /status."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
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

    async def _days(self, since: str, *kinds: str, key: str | None = None) -> int:
        """Distinct days (the event's own local date) with an event of these kinds (and key) since `since`."""
        marks = ",".join("?" * len(kinds))
        where = f"at >= ? AND kind IN ({marks})" + (" AND key = ?" if key is not None else "")
        row = await self.db.fetchone(f"SELECT COUNT(DISTINCT substr(at, 1, 10)) AS n FROM usage_events WHERE {where}",
                                     (since, *kinds, *([key] if key is not None else [])))
        return int(row["n"]) if row else 0

    async def first_record(self, consent: datetime) -> str:
        """«первая запись: …»: the day of his first record since his «Согласен», counted from
        it (the day itself is «в день входа»). "" once the consent is older than the events are kept: unknown."""
        entry = self.clock.local(consent).date()
        if (self.clock.today() - entry).days >= KEEP.days:
            return ""
        first = await self.db.fetchval(
            "SELECT MIN(substr(at, 1, 10)) FROM usage_events WHERE kind = 'capture' AND key = 'recorded'"
            " AND substr(at, 1, 10) >= ?", (entry.isoformat(),))
        if not first:
            return "первая запись: нет"
        n = (datetime.fromisoformat(first).date() - entry).days
        return "первая запись: " + ("в день входа" if n == 0 else f"на {n + 1}-й день")

    async def guest_lines(self, days: int = PILOT, consent: datetime | None = None) -> list[str]:
        """A guest's lines under his name in /users: his first record since «Согласен» (with a consent), then days
        with his own action, records and the dated ones, corrections, questions, mornings sent, days the app was
        opened; the second only with something in the window. Counters only, never content."""
        lines = [first] if consent is not None and (first := await self.first_record(consent)) else []
        since = (self.clock.now() - timedelta(days=days)).isoformat()
        active, app = await self._days(since, *ACTIONS), await self._days(since, "app", key="open")
        counts = await self.counts(days)
        mornings = counts.get(("brief", "morning"), 0)
        if active or app or mornings:
            fixes = counts.get(("capture", "wrong"), 0) + counts.get(("command", "undo"), 0)
            lines.append(f"за {days} дн.: дней с делом {active}, записей {counts.get(('capture', 'recorded'), 0)}, "
                         f"со сроком {counts.get(('capture', 'dated'), 0)}, «Не то»/undo {fixes}, "
                         f"вопросов {counts.get(('assistant', 'question'), 0)}, утр {mornings}, приложение: {app} дн.")
        return lines
