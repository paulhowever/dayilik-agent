"""«переименуй X с «Прочитать» на «Законспектировать», без дд»: a new title (and the date off) with «Да»."""

from __future__ import annotations

import re
from html import escape
from typing import TYPE_CHECKING, Any

from planner.models import ItemStatus, ItemType
from planner.services import capture
from planner.services.chat_actions.base import Prepared, Proposed
from planner.services.chat_actions.done import _words, items_matched
from planner.services.chat_actions.move import UNDATED_RE

if TYPE_CHECKING:
    from planner.context import AppContext

ARROW = re.compile(r"\s*(?:->|→)\s*")
UNDATED_SAID_RE = re.compile(r"\bбез\s+(?:дд|дат\w*|дедлайн\w*|срок\w*)")  # the «без дд» form too
TAIL_RE = re.compile(r",?\s*" + UNDATED_SAID_RE.pattern + r"\s*$")  # «Прочитать, без дд»: the date off, no title


def normalize(arg: str) -> Proposed | None:
    """«без даты: слова -> новое название» → «1 слова -> новое название»; None without the words or the title."""
    parts = ARROW.split(arg, maxsplit=1)
    if len(parts) != 2:
        return None
    old, new = (part.strip() for part in parts)
    head, colon, words = old.partition(":")
    undated = bool(colon and UNDATED_RE.search(head.lower()))
    words = words.strip() if undated else old
    if tail := TAIL_RE.search(new.lower()):
        new, undated = new[:tail.start()].strip(), True
    if not _words(words) or not _words(new):
        return None
    return Proposed("rename", f"{int(undated)} {words[:120]} -> {new[:120]}")


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    """«Переименовать? <line> → «new»» for the item the words name, or what to say instead."""
    undated, _, rest = p.arg.partition(" ")
    words, _, new = rest.partition(" -> ")
    found = await items_matched(ctx, words)
    if not found:
        return Prepared(f"Не нашёл в плане «{escape(words)}». Напиши, как дело названо в плане.")
    item = found[0]
    off = (undated == "1" or bool(UNDATED_SAID_RE.search(question.lower()))) and item.start_at is not None
    closing = f"<b>Переименовать?</b> {capture.line(ctx, item, topic=False)} → «{escape(new)}»{', без даты' * off}"
    return Prepared(proposed=Proposed("rename", f"{int(off)} {item.id} {new}"), closing=closing)


async def apply(ctx: AppContext, p: Proposed) -> str:
    undated, item_id, new = p.arg.split(" ", 2)
    item = await ctx.items.get(int(item_id))
    if item is None or item.status != ItemStatus.ACTIVE:
        return "<i>уже закрыто</i>"
    changes: dict[str, Any] = {"title": new} if item.title != new else {}
    if undated == "1" and item.start_at is not None:  # as move «без даты», in the same /undo
        changes.update(start_at=None, end_at=None, all_day=False)
        if item.type in (ItemType.DEADLINE, ItemType.EVENT):
            changes["type"] = ItemType.TASK
    if not changes:
        return "<i>и так: ничего не менял</i>"
    await ctx.actions.update(int(item_id), action="rename", **changes)
    return f"✅ <i>переименовал: «{escape(new)}»</i>"
