
from __future__ import annotations

import logging
from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.features.proactive import store
from planner.features.proactive.common import Target, active_between, deliver, hhmm, one_line, planned_day
from planner.features.proactive.prompts import send_prompt
from planner.features.proactive.store import Offer, Prompt
from planner.models import Item, ItemStatus, ItemType
from planner.services.actions import ItemNotFound
from planner.text.dates import fmt_day

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

NOTHING = "Открытых пунктов на сегодня нет."


async def rollover_unanswered(ctx: AppContext) -> list[int]:
    """Move items left unanswered in an earlier review to today, once per item. Returns the moved ids.

    Runs at the start of the morning and the evening job; idempotent."""
    today = ctx.clock.today()
    rolled: list[int] = []
    for item_id in await store.unanswered_before(ctx.db, today):
        await store.resolve_before(ctx.db, item_id, today)
        item = await ctx.items.get(item_id)
        if item is None or item.status != ItemStatus.ACTIVE or item.meta.get("rrule"):
            continue
        planned = planned_day(ctx, item)
        if planned is None or planned >= today:
            continue  # closed or re-dated in the meantime
        if await store.autorolled(ctx.db, item_id):
            continue  # moved once already: the evening review asks instead
        try:
            await ctx.actions.postpone(item_id, (today - planned).days, actor="bot")
        except ItemNotFound:
            continue
        await store.mark_autorolled(ctx.db, item_id, today)
        rolled.append(item_id)
    if rolled:
        log.info("evening review: auto-rolled %d items", len(rolled))
    return rolled


async def stuck_items(ctx: AppContext, today: date) -> list[Item]:
    """Auto-rolled once, still open and overdue, not asked about yet."""
    stuck: list[Item] = []
    for item_id in await store.not_asked_autorolled(ctx.db):
        item = await ctx.items.get(item_id)
        if item is None or item.status != ItemStatus.ACTIVE:
            await store.clear_autoroll(ctx.db, item_id)
            continue
        planned = planned_day(ctx, item)
        if planned is not None and planned < today:
            stuck.append(item)
    return stuck


def evening_line(ctx: AppContext, item: Item, *, rolled: bool = False) -> str:
    t = hhmm(ctx, item)
    line = f"{t + ' ' if t else ''}{escape(one_line(item.title))}"
    if item.type == ItemType.DEADLINE:
        line += " (дедлайн)"
    if rolled:
        line += " <i>(перенесено без ответа)</i>"
    return line


def stuck_line(ctx: AppContext, item: Item) -> str:
    planned = planned_day(ctx, item)
    return f"{escape(one_line(item.title))}{f' — с {fmt_day(planned)}' if planned else ''}"


async def build_evening(ctx: AppContext, day: date) -> Prompt | None:
    """Today's active items (recurring series excluded: «Сделано» would close the whole series)."""
    items = [i for _, i in await active_between(ctx, day, day + timedelta(days=1), recurring=False)
             if not i.meta.get("schedule_key")]  # classes from the timetable are not to-dos
    rolled = {i.id for i in items if await store.autorolled(ctx.db, i.id or 0)}
    offers = [Offer(i.id, "evening", evening_line(ctx, i, rolled=i.id in rolled)) for i in items if i.id]
    offers += [Offer(i.id, "stuck", stuck_line(ctx, i)) for i in await stuck_items(ctx, day) if i.id]
    mood = 0 if await ctx.kv.get("ask_mood") else None
    if not offers and mood is None:
        return None
    header = f"🌙 <b>Разбор дня, {fmt_day(day)}</b>"
    header += "\nЧто сделано, что переносим?" if offers else f"\n{NOTHING}"
    return Prompt(kind="evening", day=day, header=header, offers=offers, mood=mood)


async def run_evening(ctx: AppContext, target: Target | None = None) -> int | None:
    if target is None:
        await rollover_unanswered(ctx)
    prompt = await build_evening(ctx, ctx.clock.today())
    if prompt is None:
        if target is not None:
            sent = await deliver(ctx, "evening", NOTHING, target=target)
            return sent[1] if sent else None
        return None
    msg_id = await send_prompt(ctx, prompt, target)
    if msg_id is not None:
        await store.mark_asked(ctx.db, [o.item_id for o in prompt.offers if o.kind == "stuck"])
    return msg_id
