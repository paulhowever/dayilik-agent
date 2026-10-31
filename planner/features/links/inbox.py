
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from planner.features.links.common import linked
from planner.llm.base import LLMError
from planner.models import IncomingMessage
from planner.text.links import message_link
from planner.topics import IGNORED_ROLES, NO_LLM_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

TASK = "inbox_route"
GENERAL = "general"
MAX_CHARS = 2000
ROLE_HINTS = {
    "summary": "…",
    "itmo": "…",
    "gym": "…",
    "work": "…",
    "it": "…",
    "docs": "…",
    "fam": "…",
    "me": "…",
    "rhythm": "…",
}
SYSTEM_PROMPT = (
    "…"
    "…"
    "…"
)


def route_schema(roles: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"topic": {"type": "string", "enum": [*roles, GENERAL]}},
        "required": ["topic"],
        "additionalProperties": False,
    }


def _content(msg: IncomingMessage, text: str, topics: dict[str, str]) -> str:
    lines = ["…"]
    for role, name in topics.items():
        hint = ROLE_HINTS.get(role, f"…{name}»")
        lines.append(f"- {role}: {hint}")
    lines.append(f"- {GENERAL}…")
    if msg.forward_from:
        lines.append(f"…{msg.forward_from}")
    lines.append(f"…{text[:MAX_CHARS]}")
    return "\n".join(lines)


async def is_inbox(ctx: AppContext, msg: IncomingMessage) -> bool:
    if ctx.chat_id is not None and msg.chat_id != ctx.chat_id:
        return False
    inbox = int(await ctx.kv.get("inbox_thread_id") or 0)
    if inbox == 0:
        return msg.thread_id is None and msg.topic in (None, GENERAL)
    return msg.thread_id == inbox


async def _replay(ctx: AppContext, msg: IncomingMessage) -> bool:
    row = await ctx.db.fetchone(
        "SELECT role FROM inbox_routes WHERE chat_id = ? AND msg_id = ?", (msg.chat_id, msg.msg_id)
    )
    if row is None:
        return False
    msg.topic = row["role"]
    return row["role"] in NO_LLM_ROLES


async def classify(ctx: AppContext, msg: IncomingMessage, text: str, topics: dict[str, str]) -> str | None:
    try:
        result = await ctx.llm.complete(
            TASK, route_schema(list(topics)), "text", system=SYSTEM_PROMPT, content=_content(msg, text, topics),
        )
    except LLMError as exc:
        log.warning("inbox routing failed: %s", type(exc).__name__)
        return None
    role = result.get("topic")
    return role if isinstance(role, str) and role in topics else None


async def route(ctx: AppContext, msg: IncomingMessage) -> bool:
    if not await is_inbox(ctx, msg):
        return False
    if msg.edited_date is not None:
        return await _replay(ctx, msg)
    text = (msg.text or msg.transcript or "").strip()
    if not text:
        return False
    known = {t.role: t for t in await ctx.topics.all()
             if t.thread_id is not None and t.role != GENERAL and t.role not in IGNORED_ROLES}
    if msg.thread_id is not None:
        known.pop(msg.topic or "", None)
    if not known:
        return False
    role = await classify(ctx, msg, text, {r: t.name for r, t in sorted(known.items())})
    if role is None:
        return False
    target = known[role]
    copy_id = await ctx.tg.copy(msg.chat_id, msg.msg_id, thread_id=target.thread_id, chat_id=msg.chat_id)
    link = message_link(msg.chat_id, copy_id, target.thread_id)
    await ctx.tg.send(f"→ {linked(target.name, link)}", thread_id=msg.thread_id, reply_to=msg.msg_id,
                      chat_id=msg.chat_id)
    await ctx.db.execute(
        "INSERT OR REPLACE INTO inbox_routes (chat_id, msg_id, role, thread_id, copy_msg_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (msg.chat_id, msg.msg_id, role, target.thread_id, copy_id, ctx.clock.now().isoformat()),
    )
    log.info("inbox message %s routed to %s", msg.msg_id, role)
    if await ctx.kv.get("auto_delete_inbox"):
        await ctx.tg.delete(msg.msg_id, chat_id=msg.chat_id)
        msg.msg_id, msg.thread_id = copy_id, target.thread_id
    msg.topic = role
    return role in NO_LLM_ROLES
