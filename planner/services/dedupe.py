"""One plan line = one item, however many times the owner posts, copies or re-pins the plan.

Twins: the same day (or both undated) and the same words («сдать отчёт» = «отчёт - сдать»), or the same
start time and one title inside the other («англ» 10:00 = «английский (обяз.)» 10:00), or a class from my.itmo and
a hand-made class of the timetable at the same time, or two lines without a time on one day, one title inside the
other, of one subject («матан» and «кр по матану»)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Iterable

from planner.models import Item, ItemStatus
from planner.text.similar import close_title, same_title, title_key

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

OPEN = (ItemStatus.ACTIVE, ItemStatus.PROPOSED)


def _day(ctx: AppContext, item: Item) -> date | None:
    return ctx.clock.local(item.start_at).date() if item.start_at else None


def _time(ctx: AppContext, item: Item) -> time | None:
    return None if item.start_at is None or item.all_day else ctx.clock.local(item.start_at).time()


def twins(ctx: AppContext, a: Item, b: Item, *, same_day: bool = False) -> bool:
    """same_day: the caller already knows both happen that day (occurrences of a recurring series)."""
    if not same_day and _day(ctx, a) != _day(ctx, b):
        return False
    ta, tb = _time(ctx, a), _time(ctx, b)
    if ta is not None and tb is not None and ta != tb:
        return False  # two trainings at 10:00 and 19:00 are two
    if same_title(a.title, b.title):
        return True
    if ta is not None and ta == tb and _class(a) and _class(b) and _class(a) != _class(b):
        return True  # «английский (обяз.)» from the settings and «English (практика)» from my.itmo at 10:00
    if ta is None and tb is None and a.start_at is not None and b.start_at is not None and one_deed(a, b):
        return True
    return ta is not None and ta == tb and close_title(a.title, b.title)


def fuller(a: Item, b: Item) -> Item:
    """Of two lines of one deed, the one that says more («кр по матану» over «матан»)."""
    return b if len(title_key(b.title)) > len(title_key(a.title)) else a


def one_deed(a: Item, b: Item) -> bool:
    """One title inside the other, and the same subject, or the short line is only its subject's name: «матан» is
    «кр по матану» that day. Without a subject, «англ» and «английский (обяз.)» stay two."""
    if not close_title(a.title, b.title):
        return False
    short = b if fuller(a, b) is a else a
    if short.subject and same_title(short.title, short.subject):
        return True
    return bool(a.subject) and (a.subject or "").casefold() == (b.subject or "").casefold()


def _class(item: Item) -> str | None:
    """Where a class comes from: my.itmo or the hand-made timetable (settings «classes»)."""
    key = item.meta.get("schedule_key")
    return None if not key else ("myitmo" if key == "myitmo" else "settings")


def _rank(item: Item) -> tuple[int, int, int, int]:
    """Which twin stays: a timed one, then one with a meeting link (my.itmo), then the newest message (the
    re-pinned plan), then the newest item."""
    return (0 if item.all_day else 1, 1 if item.meta.get("link") else 0, item.source_msg_id or 0, item.id or 0)


def unique(ctx: AppContext, items: Iterable[Item], *, one_day: bool = False) -> list[Item]:
    """Drop twins from a list for display, keeping order and the best-ranked one of each group.
    one_day: all items are on the same day (recurring series included)."""
    kept: list[Item] = []
    for item in items:
        for n, other in enumerate(kept):
            if twins(ctx, item, other, same_day=one_day):
                if _rank(item) > _rank(other):
                    kept[n] = item
                break
        else:
            kept.append(item)
    return kept


def _other_message(ctx: AppContext, a: Item, b: Item) -> bool:
    """b comes from another message of the owner's: the same chat, or the group and his private chat with the bot
    (a line sent there is recorded under the private chat's message id). A line recorded from the groupmates'
    chat counts as his too: news there must not double what his plan has."""
    if b.source_msg_id is None:
        return False
    if a.source_chat_id == b.source_chat_id:
        return a.source_msg_id != b.source_msg_id
    return _his(ctx, a.source_chat_id) and _his(ctx, b.source_chat_id)


def _his(ctx: AppContext, chat_id: int | None) -> bool:
    return ctx.owner.owns_chat(chat_id) or (chat_id is not None and chat_id == ctx.group_chat)


async def _routine_twin(ctx: AppContext, item: Item, among: Callable[[Item], bool] | None) -> Item | None:
    """The same routine written in another copy of the plan: same words, same rule, any start date."""
    for other in await ctx.items.recurring((ItemStatus.ACTIVE, ItemStatus.PROPOSED)):
        if (_other_message(ctx, item, other) and other.meta.get("rrule") == item.meta.get("rrule")
                and (among is None or among(other)) and same_title(other.title, item.title)):
            return other
    return None


async def find_twin(ctx: AppContext, item: Item, *, among: Callable[[Item], bool] | None = None) -> Item | None:
    """An open item from another message of the owner's (the same chat, or the group and his private chat) that
    `item` duplicates. among: only of the items it takes (the groupmates' chat is told the twin)."""
    if item.meta.get("rrule"):
        return await _routine_twin(ctx, item, among)
    day = _day(ctx, item)
    if day is None:
        candidates = await ctx.items.query(statuses=OPEN, undated=True)
    else:
        start = datetime.combine(day, time(), tzinfo=ctx.clock.tz)
        candidates = await ctx.items.query(statuses=OPEN, start_from=start, start_before=start + timedelta(days=1))
    for other in candidates:
        if (other.meta.get("rrule") or not _other_message(ctx, item, other)
                or (among is not None and not among(other))):
            continue
        if twins(ctx, item, other):
            return other
    return None
