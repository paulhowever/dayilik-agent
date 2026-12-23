"""The study work of a plan as others may read it: which itmo items are study lines, what a shared view of one says,
and the line itself. Read only; the study snapshot, /dd and the groupmates' chat draw from here."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from planner.models import Item, ItemStatus, ItemType
from planner.services import share
from planner.text.agenda_lines import title
from planner.text.study import when

if TYPE_CHECKING:
    from planner.context import AppContext

COURSE_WORK = "домашка курса"  # an old glue's line until the next sync keeps the course's words on it


def from_site(item: Item) -> bool:
    """Homework the bot read from a course site."""
    return str(item.meta.get("source", "")).startswith("hw:")


def relayable(item: Item, *, button: bool = False) -> bool:
    """A study item the owner wrote himself, or homework the bot read from a course site (the groupmates have the
    same): not a class from my.itmo, not a routine, not a note. button (share_default): his own
    only when he shared it."""
    own = item.source_msg_id is not None and (not button or share.marked(item))
    return share.can(item) and (own or from_site(item))


def seen(item: Item, *, button: bool) -> Item:
    """The item as the chat has it. button: his line that holds a course's homework (the homework feature glue) is the
    course's own, in its words and with its date, shared or not: that work is everybody's. A
    glue of before the course's words were kept on the line has no date until the next sync. His line done is the
    course's work still open until the site says it is done."""
    hw = item.meta.get("hw")
    if not button or not hw:
        return item
    due, all_day = hw.get("due") or (None, False)
    open_work = item.status == ItemStatus.DONE and hw.get("done") is False  # he did his part, the course's is open
    return item.copy(status=ItemStatus.ACTIVE if open_work else item.status,
                     title=hw.get("title") or COURSE_WORK, start_at=datetime.fromisoformat(due) if due else None,
                     end_at=None, all_day=all_day, type=ItemType.DEADLINE if due else ItemType.TASK,
                     source_chat_id=None, source_msg_id=None, meta={"source": f"hw:{hw['uid']}", "url": hw["url"]})


def line(ctx: AppContext, item: Item) -> str:
    """«📌 лаба 3 · до сб, 24 окт»."""
    said = when(ctx.clock, item)
    return f"📌 {title(item)} · {said}" if said else f"📌 {title(item)}"


async def open_items(ctx: AppContext) -> list[Item]:
    """The owner's open study items by date (undated last), shared or not: for his own lists. What the chat, its
    commands and the study layer may see is shared_items."""
    return [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE], topic="itmo") if relayable(i)]


async def shared_items(ctx: AppContext) -> list[Item]:
    """The open study items the groupmates may see, by date (undated last), in one query: the lines of the plan
    written before the chat was set up are listed too, not only what has already gone there."""
    button = await share.by_button(ctx)
    done = await ctx.items.query(statuses=[ItemStatus.DONE], topic="itmo") if button else []
    done = [i for i in done if i.meta.get("hw")]
    views = [seen(i, button=button) for i in [*await open_items(ctx), *done]]  # done: his part, the course's open
    return [v for v in views if relayable(v, button=button)]
