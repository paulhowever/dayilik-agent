
from __future__ import annotations

import logging
from datetime import datetime, time

from aiogram.types import InlineKeyboardMarkup

from planner.clock import Clock
from planner.db import Database
from planner.repo.misc import KVSettings, MutesRepo, TopicsRepo
from planner.tg import Messenger

log = logging.getLogger(__name__)


def _hhmm(value: str) -> time:
    h, m = value.strip().split(":")
    return time(int(h), int(m))


def in_quiet_hours(now: datetime, spec: str) -> bool:
    """spec like '23:30-08:00'; windows may wrap midnight."""
    start_s, end_s = spec.split("-")
    start, end = _hhmm(start_s), _hhmm(end_s)
    t = now.timetz().replace(tzinfo=None)
    if start <= end:
        return start <= t < end
    return t >= start or t < end


class Notifier:
    def __init__(
        self, *, tg: Messenger, kv: KVSettings, mutes: MutesRepo, topics: TopicsRepo, db: Database, clock: Clock
    ) -> None:
        self.tg = tg
        self.kv = kv
        self.mutes = mutes
        self.topics = topics
        self.db = db
        self.clock = clock

    async def sent_today(self) -> int:
        day = self.clock.today().isoformat()
        return int(await self.db.fetchval("SELECT COUNT(*) FROM proactive_log WHERE day = ? AND sent = 1", (day,)) or 0)

    async def _log(self, kind: str, sent: bool, reason: str | None = None) -> None:
        now = self.clock.now()
        await self.db.execute(
            "INSERT INTO proactive_log (ts, day, kind, sent, reason) VALUES (?, ?, ?, ?, ?)",
            (now.isoformat(), now.date().isoformat(), kind, int(sent), reason),
        )

    async def send(
        self,
        kind: str,
        text: str,
        *,
        topic: str = "summary",
        kb: InlineKeyboardMarkup | None = None,
        mute_topic: str | None = None,
        defer: bool = True,
    ) -> int | None:
        now = self.clock.now()
        if mute_topic and await self.mutes.is_muted(mute_topic, now):
            await self._log(kind, False, "muted")
            return None
        if in_quiet_hours(now, await self.kv.get("quiet_hours")):
            if defer:
                await self.db.execute(
                    "INSERT INTO outbox (created_at, kind, topic, text, kb, mute_topic) VALUES (?, ?, ?, ?, ?, ?)",
                    (now.isoformat(), kind, topic, text, kb.model_dump_json() if kb else None, mute_topic),
                )
            await self._log(kind, False, "quiet_hours")
            return None
        if await self.sent_today() >= int(await self.kv.get("push_limit")):
            await self._log(kind, False, "daily_limit")
            log.info("proactive %s skipped: daily limit", kind)
            return None
        thread_id = await self.topics.thread_for(topic)
        msg_id = await self.tg.send(text, thread_id=thread_id, kb=kb)
        await self._log(kind, True)
        return msg_id

    async def flush_outbox(self) -> int:
        if in_quiet_hours(self.clock.now(), await self.kv.get("quiet_hours")):
            return 0
        rows = await self.db.fetchall("SELECT * FROM outbox ORDER BY id")
        sent = 0
        for row in rows:
            kb = InlineKeyboardMarkup.model_validate_json(row["kb"]) if row["kb"] else None
            await self.db.execute("DELETE FROM outbox WHERE id = ?", (row["id"],))
            if await self.send(row["kind"], row["text"], topic=row["topic"], kb=kb, mute_topic=row["mute_topic"]):
                sent += 1
        return sent
