
from __future__ import annotations

import json
import logging
import os
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

GUEST_TURNS = timedelta(days=1)
OWNER_TURNS = timedelta(days=7)  # only the last 3 hours are read (services/assistant.py), a week is a margin
SENT_REMINDERS = timedelta(days=30)
PENDING_INPUTS = timedelta(days=14)
PROACTIVE_LOG = timedelta(days=90)
HANDLED_REPLIES = timedelta(days=90)  # judged by the date of the message itself
CAPTURES = timedelta(days=90)  # receipts of «бот» news: «Не то» and replies to one this old no longer matter
AUDIT_FILE = "free_llm_requests.jsonl"
AUDIT_KEY = "state:audit_rotated"


async def housekeeping(ctx: AppContext) -> dict[str, int]:
    """One transaction; returns how many rows each table lost (empty counts left out)."""
    now = ctx.clock.now()
    owner_chats = sorted({c for c in (ctx.settings.owner_id, ctx.settings.planner_chat_id) if c is not None})
    marks = ",".join("?" * len(owner_chats)) or "NULL"
    watched = {sid for url in await ctx.kv.get("watch_sheets") or [] if (sid := _sheet_id(url))}
    removed: dict[str, int] = {}

    async def run(name: str, table_where: str, params: tuple) -> None:
        n = await ctx.db.fetchval(f"SELECT COUNT(*) FROM {table_where}", params)
        await ctx.db.execute(f"DELETE FROM {table_where}", params)
        if n:
            removed[name] = int(n)

    async with ctx.db.transaction():
        await run("assistant_turns", f"assistant_turns WHERE (chat_id NOT IN ({marks}) AND created_at < ?)"
                  " OR created_at < ?",
                  (*owner_chats, (now - GUEST_TURNS).isoformat(), (now - OWNER_TURNS).isoformat()))
        await run("reminders", "reminders WHERE sent = 1 AND due_at < ?", ((now - SENT_REMINDERS).isoformat(),))
        await run("pending_inputs", "pending_inputs WHERE created_at < ?", ((now - PENDING_INPUTS).isoformat(),))
        await run("proactive_log", "proactive_log WHERE day < ?", ((now - PROACTIVE_LOG).date().isoformat(),))
        await run("captures", "captures WHERE created_at < ?", ((now - CAPTURES).isoformat(),))
        await run("handled_replies",
                  "handled_replies WHERE EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = handled_replies.chat_id"
                  " AND m.msg_id = handled_replies.msg_id AND m.date < ?)", ((now - HANDLED_REPLIES).isoformat(),))
        if await ctx.db.fetchval("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sheet_watch'"):
            ids = [r[0] for r in await ctx.db.fetchall("SELECT DISTINCT sheet_id FROM sheet_watch")]
            for sid in ids:
                if sid not in watched:
                    await run("sheet_watch", "sheet_watch WHERE sheet_id = ?", (sid,))
    await _rotate_audit(ctx)
    if removed:
        log.info("housekeeping removed: %s", json.dumps(removed))
    return removed


def _sheet_id(url: object) -> str | None:
    from planner.features.signup.sheets import sheet_id

    return sheet_id(str(url))


async def _rotate_audit(ctx: AppContext) -> None:
    month = ctx.clock.today().strftime("%Y-%m")
    if await ctx.kv.get(AUDIT_KEY) == month:
        return
    path = Path(ctx.settings.data_dir) / AUDIT_FILE
    try:
        if path.exists():
            os.replace(path, path.with_suffix(".prev.jsonl"))
    except OSError as exc:
        log.warning("audit log not rotated: %s", type(exc).__name__)
        return
    await ctx.kv.set(AUDIT_KEY, month)
