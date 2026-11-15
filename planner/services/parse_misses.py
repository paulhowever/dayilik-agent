"""The owner's parse misses: «Не то» or /undo of a capture keeps the pair
«his message → what the bot recorded» as one JSON line in his own folder (data/users/<id>/parse_misses.jsonl).

This is his data on his server, like about.md: never logged (a failed write logs no text), never sent to the model,
never written for a guest. scripts/eval_misses replays the file through the parser: «верно N из M». A line has the
keys of scripts/eval_parse samples (text, date, topic) plus via («wrong» or «undo»), lines (the model's plan lines
the parser got) and got (the items recorded: title, type, date, time); the owner may add expect by hand."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import Item

log = logging.getLogger(__name__)

FILE = "parse_misses.jsonl"


def card(ctx: AppContext, item: Item) -> dict[str, Any]:
    """The item as scripts/eval_parse.card_fields shows a parsed card, in the owner's local time."""
    local = ctx.clock.local(item.start_at) if item.start_at is not None else None
    return {"title": item.title, "type": item.type.value, "date": local.date().isoformat() if local else None,
            "time": None if item.all_day or local is None else f"{local:%H:%M}"}


async def recorded_capture(ctx: AppContext, group_id: str | None) -> Any:
    """The recorded capture whose journal group /undo is about to take back, else None (and None for a guest)."""
    if not ctx.runs_instance or group_id is None:
        return None
    return await ctx.db.fetchone("SELECT * FROM captures WHERE group_id = ? AND state = 'recorded'", (group_id,))


async def keep(ctx: AppContext, row: Any, via: str) -> None:
    """Append the capture row (captures table) as one line; only for the owner. Never raises."""
    if not ctx.runs_instance or row is None:
        return
    try:
        items = [await ctx.items.get(int(i)) for i in json.loads(row["item_ids"] or "[]")]
        when = ctx.clock.local(datetime.fromisoformat(row["src_date"]))
        line = {"at": ctx.clock.now().isoformat(timespec="seconds"), "via": via, "text": row["text"],
                "date": f"{when:%Y-%m-%dT%H:%M}", "topic": row["topic"], "lines": row["lines"],
                "got": [card(ctx, i) for i in items if i is not None]}
        path = ctx.path(FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:  # never worth his press; no text logged
        log.warning("parse miss not kept: %s", type(exc).__name__)
