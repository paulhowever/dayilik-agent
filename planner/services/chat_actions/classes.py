"""Weekly classes from a file: new rows of the setting `classes` —
one save, so one journal group /undo takes back; the setting's hook syncs the week's events at once."""

from __future__ import annotations

import json
from html import escape
from typing import TYPE_CHECKING, Any

from planner.services.chat_actions.base import Proposed
from planner.services.setting_save import save_setting
from planner.settings import validate_setting
from planner.text.schedule import parse_classes

if TYPE_CHECKING:
    from planner.context import AppContext


def same(entry: dict[str, Any]) -> tuple[str, str, str]:
    """One class whatever its key: the title, the weekday, the start."""
    return str(entry.get("title", "")).casefold(), str(entry.get("day", "")), str(entry.get("start", ""))


def describe(p: Proposed) -> str:
    labels = "; ".join(escape(s.label()) for s in parse_classes(json.loads(p.arg)))
    return f"каждую неделю в плане: {labels}"


async def apply(ctx: AppContext, p: Proposed) -> str:
    current = list(await ctx.kv.get("classes") or [])
    have = {same(e) for e in current if isinstance(e, dict)}
    added = [e for e in json.loads(p.arg) if same(e) not in have]
    if not added:
        return "<i>эти пары и так в расписании (/classes)</i>"
    notes = await save_setting(ctx, "classes", validate_setting("classes", [*current, *added]))
    return "\n".join([f"✅ <i>пар в расписании +{len(added)} (/classes)</i>", *notes])
