
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from planner.llm.base import LLMError
from planner.features.base import Route
from planner.models import IncomingMessage
from planner.topics import IGNORED_ROLES, NO_LLM_ROLES, UNREAD_ROLES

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
    if ctx.owner.chat_id is not None and msg.chat_id != ctx.owner.chat_id:
        return False
    inbox = int(await ctx.kv.get("inbox_thread_id") or 0)
    if inbox == 0:
        return msg.thread_id is None and msg.topic in (None, GENERAL)
    return msg.thread_id == inbox


async def _replay(ctx: AppContext, msg: IncomingMessage) -> Route | None:
    row = await ctx.db.fetchone(
        "SELECT role FROM inbox_routes WHERE chat_id = ? AND msg_id = ?", (msg.chat_id, msg.msg_id)
    )
    if row is None:
        return None
    return Route(consumed=row["role"] in NO_LLM_ROLES, topic=row["role"])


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


async def route(ctx: AppContext, msg: IncomingMessage) -> Route | None:
    if not await is_inbox(ctx, msg) or not await ctx.kv.get("inbox"):
        return None
    if msg.edited_date is not None:
        return await _replay(ctx, msg)
    text = (msg.text or msg.transcript or "").strip()
    if not text:
        return None
    known = {t.role: t for t in await ctx.topics.all()
             if t.thread_id is not None and t.role not in (GENERAL, "bot") and t.role not in IGNORED_ROLES
             and t.role not in UNREAD_ROLES}
    if msg.thread_id is not None:
        known.pop(msg.topic or "", None)
    if not known:
        return None
    role = await classify(ctx, msg, text, {r: t.name for r, t in sorted(known.items())})
    if role is None:
        return None
    target = known[role]
    await ctx.db.execute(
        "INSERT OR REPLACE INTO inbox_routes (chat_id, msg_id, role, thread_id, copy_msg_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (msg.chat_id, msg.msg_id, role, target.thread_id, None, ctx.clock.now().isoformat()),
    )
    log.info("inbox message %s routed to %s", msg.msg_id, role)
    await ctx.tg.react(msg.msg_id, "👌", chat_id=msg.chat_id)
    return Route(consumed=role in NO_LLM_ROLES, topic=role)
