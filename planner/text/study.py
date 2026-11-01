
from __future__ import annotations

from typing import TYPE_CHECKING

from planner.models import ItemType
from planner.services.agenda import hhmm
from planner.text.dates import fmt_day

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import Item


def when(ctx: AppContext, item: Item) -> str:
    """«до сб, 24 окт» for a deadline, «сб, 24 окт, 15:00» for a timed one, '' without a date."""
    if item.start_at is None:
        return ""
    day = fmt_day(ctx.clock.local(item.start_at), ctx.clock.today())
    if item.type == ItemType.DEADLINE:
        return f"до {day}"
    time = hhmm(ctx, item)
    return f"{day}, {time}" if time else day


def work_url(item: Item) -> str | None:
    url = item.meta.get("url") or (item.meta.get("hw") or {}).get("url")
    return url if isinstance(url, str) and url.startswith(("https://", "http://")) else None
