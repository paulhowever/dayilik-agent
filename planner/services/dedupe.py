
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Iterable

from planner.models import Item, ItemStatus
from planner.text.segment import is_plain_heading
from planner.text.similar import close_title, same_title

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

OPEN = (ItemStatus.ACTIVE, ItemStatus.PROPOSED)
DONE_FLAG = "dedupe_v1_done"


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
        return True
    return ta is not None and ta == tb and close_title(a.title, b.title)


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


async def _routine_twin(ctx: AppContext, item: Item) -> Item | None:
    """The same routine written in another copy of the plan: same words, same rule, any start date."""
    rows = await ctx.db.fetchall("SELECT * FROM items WHERE status IN ('active', 'proposed') AND meta LIKE ?",
                                 ('%"rrule"%',))
    for other in (Item.from_row(r) for r in rows):
        if (other.source_msg_id is not None and other.source_chat_id == item.source_chat_id
                and other.source_msg_id != item.source_msg_id and other.meta.get("rrule") == item.meta.get("rrule")
                and same_title(other.title, item.title)):
            return other
    return None


async def find_twin(ctx: AppContext, item: Item) -> Item | None:
    if item.meta.get("rrule"):
        return await _routine_twin(ctx, item)
    day = _day(ctx, item)
    if day is None:
        candidates = await ctx.items.query(statuses=OPEN, undated=True)
    else:
        start = datetime.combine(day, time(), tzinfo=ctx.clock.tz)
        candidates = await ctx.items.query(statuses=OPEN, start_from=start, start_before=start + timedelta(days=1))
    for other in candidates:
        if other.meta.get("rrule") or other.source_msg_id is None:
            continue
        if other.source_chat_id != item.source_chat_id or other.source_msg_id == item.source_msg_id:
            continue
        if twins(ctx, item, other):
            return other
    return None


async def merge_existing(ctx: AppContext) -> int:
    if await ctx.kv.get(DONE_FLAG):
        return 0
    items = [i for i in await ctx.items.query(statuses=OPEN) if not i.meta.get("rrule") and i.source_msg_id]
    drop: list[Item] = [i for i in items if is_plain_heading(i.title.strip())]
    rest = [i for i in items if i not in drop]
    for keep in unique(ctx, rest):
        drop += [i for i in rest if i is not keep and twins(ctx, i, keep)]
    async with ctx.actions.group("dedupe", actor="bot", background=True) as g:
        for item in drop:
            await g.save(item, item.copy(status=ItemStatus.DROPPED))
    await ctx.kv.set(DONE_FLAG, True)
    if drop:
        log.info("dedupe: dropped %d duplicate or heading items", len(drop))
    return len(drop)
