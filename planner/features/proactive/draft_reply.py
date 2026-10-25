
from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING

from planner.features.proactive.store import StoredDraft
from planner.models import IncomingMessage, Item, ItemStatus
from planner.text.dates import plan_week_monday
from planner.text.diff import diff_segments
from planner.text.segment import Segment, segment_message
from planner.topics import NOTE_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)


def redate(ctx: AppContext, item: Item, parsed: Item) -> Item | None:
    if parsed.start_at is None:
        return None
    if not parsed.all_day:
        changed = item.copy(start_at=parsed.start_at, end_at=parsed.end_at, all_day=False)
    elif item.start_at is None:
        changed = item.copy(start_at=parsed.start_at, end_at=None, all_day=True)
    else:
        cur = ctx.clock.local(item.start_at)
        start = datetime.combine(ctx.clock.local(parsed.start_at).date(), cur.time(), tzinfo=ctx.clock.tz)
        delta = start - cur
        changed = item.copy(start_at=start, end_at=item.end_at + delta if item.end_at else None)
    same = (changed.start_at, changed.end_at, changed.all_day) == (item.start_at, item.end_at, item.all_day)
    return None if same else changed


def anchored(ctx: AppContext, msg: IncomingMessage, monday: date) -> IncomingMessage:
    if plan_week_monday(ctx.clock.local(msg.when).date()) == monday:
        return msg
    sunday_before = datetime.combine(monday - timedelta(days=1), time(12), tzinfo=ctx.clock.tz)
    return replace(msg, date=sunday_before, edited_date=None)


async def handle_draft_reply(ctx: AppContext, msg: IncomingMessage, draft: StoredDraft) -> None:
    new = segment_message(msg.text, msg.struck, whole=msg.topic in NOTE_ROLES)
    await ctx.messages.replace_segments(msg.chat_id, msg.msg_id, new)
    old = [Segment(idx=e["idx"], text=e["text"], hash=e["hash"], day=e["day"]) for e in draft.entries]
    linked = {int(e["idx"]): [int(i) for i in e["items"]] for e in draft.entries}

    diff = diff_segments(old, new)
    moved = [(o, n) for o, n in diff.changed if linked.get(o.idx) and not n.struck]
    fresh = [n for o, n in diff.changed if not linked.get(o.idx)] + diff.added
    fresh = [n for n in fresh if not n.struck]
    targets = sorted(fresh + [n for _, n in moved], key=lambda s: s.idx)

    parsed: dict[int, list[Item]] = {}
    if targets:
        result = await ctx.parser.parse(anchored(ctx, msg, draft.monday), new, targets)
        for d in result.drafts:
            parsed.setdefault(d.segment.idx, []).append(d.item)

    created: list[Item] = []
    redated = 0
    async with ctx.actions.group("edit", actor="user") as g:
        for o, n in moved:
            if not parsed.get(n.idx):
                continue
            for item_id in linked[o.idx]:
                item = await ctx.items.get(item_id)
                if item is None or item.status != ItemStatus.ACTIVE or item.meta.get("rrule"):
                    continue
                updated = redate(ctx, item, parsed[n.idx][0])
                if updated is not None:
                    await g.save(item, updated)
                    redated += 1
        for seg in sorted(fresh, key=lambda s: s.idx):
            for draft_item in parsed.get(seg.idx, []):
                created.append(await g.save(None, draft_item, "create"))
    await ctx.intake.show_cards(msg, created)

    parts = []
    if created:
        parts.append(f"…{len(created)}")
    if redated:
        parts.append(f"…{redated}")
    note = "…" + (", ".join(parts) + "." if parts else "…")
    await ctx.tg.send(note, thread_id=msg.thread_id, reply_to=msg.msg_id, chat_id=msg.chat_id)
    log.info("weekly draft reply: %d new, %d re-dated", len(created), redated)
