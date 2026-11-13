
from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from planner.services.metrics import KEEP
from planner.text.links import sheet_id

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

GUEST_TURNS = timedelta(days=1)  # turns of chats that are not this context's (the old guests' chats)
OWNER_TURNS = timedelta(days=7)  # only the last 3 hours are read (services/assistant.py), a week is a margin
SENT_REMINDERS = timedelta(days=30)
PENDING_INPUTS = timedelta(days=14)
PROACTIVE_LOG = timedelta(days=90)
HANDLED_REPLIES = timedelta(days=90)  # judged by the date of the message itself
USAGE_EVENTS = KEEP  # the metrics' own retention (services/metrics)
SEEN_UPDATES = timedelta(days=1)  # a copy comes again within minutes of the first (bot/middleware.SeenUpdates)
CAPTURES = timedelta(days=90)  # receipts of «бот» news: «Не то» and replies to one this old no longer matter


async def housekeeping(ctx: AppContext) -> dict[str, int]:
    """One transaction; returns how many rows each table lost (empty counts left out)."""
    now = ctx.clock.now()
    watched = {sid for url in await ctx.kv.get("watch_sheets") or [] if (sid := _sheet_id(url))}
    removed: dict[str, int] = {}

    async def run(name: str, table_where: str, params: tuple) -> None:
        n = await ctx.db.fetchval(f"SELECT COUNT(*) FROM {table_where}", params)
        await ctx.db.execute(f"DELETE FROM {table_where}", params)
        if n:
            removed[name] = int(n)

    async with ctx.db.transaction():
        if n := await ctx.turns.prune(ctx.owner.chats, now - GUEST_TURNS, now - OWNER_TURNS):
            removed["assistant_turns"] = n
        await run("reminders", "reminders WHERE sent = 1 AND due_at < ?", ((now - SENT_REMINDERS).isoformat(),))
        await run("pending_inputs", "pending_inputs WHERE created_at < ?", ((now - PENDING_INPUTS).isoformat(),))
        await run("proactive_log", "proactive_log WHERE day < ?", ((now - PROACTIVE_LOG).date().isoformat(),))
        await run("usage_events", "usage_events WHERE at < ?", ((now - USAGE_EVENTS).isoformat(),))
        await run("captures", "captures WHERE created_at < ?", ((now - CAPTURES).isoformat(),))
        await run("seen_updates", "seen_updates WHERE at < ?", ((now - SEEN_UPDATES).isoformat(),))
        await run("handled_replies",
                  "handled_replies WHERE EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = handled_replies.chat_id"
                  " AND m.msg_id = handled_replies.msg_id AND m.date < ?)", ((now - HANDLED_REPLIES).isoformat(),))
        if await ctx.db.fetchval("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sheet_watch'"):
            ids = [r[0] for r in await ctx.db.fetchall("SELECT DISTINCT sheet_id FROM sheet_watch")]
            for sid in ids:
                if sid not in watched:
                    await run("sheet_watch", "sheet_watch WHERE sheet_id = ?", (sid,))
    if removed:
        log.info("housekeeping removed: %s", json.dumps(removed))
    return removed


def _sheet_id(url: object) -> str | None:
    return sheet_id(str(url))

