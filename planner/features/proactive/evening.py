"""Evening review (22:00).

Check mode (setting evening_check, the owner's default): his plan is the truth (plan_source board: the plan in the
base the bot's posts show; pin: his pinned plan), the bot only checks it.
Classes and trainings are listed as «было» (they always happen, nothing to mark), today's tasks get one
«Сделано» button, nothing is moved by the bot, and «Не забыли?» lists tomorrow's events the bot knows about
(irregular classes, later matches) that the owner's plan does not mention.

Review mode: today's open items with Сделано / На завтра / Снять. No answer -> the item is moved to the next
day once (actor bot, plan_event rolled_over); unanswered again -> the next review asks «висит второй день».
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.features.proactive import routines, store
from planner.features.proactive.common import (
    Target,
    active_between,
    deliver,
    hhmm,
    matches_word,
    one_line,
    planned_day,
)
from planner.features.proactive.prompts import send_prompt
from planner.features.proactive.store import Offer, Prompt
from planner.services.agenda import is_own, own_team_ids
from planner.models import Item, ItemStatus, ItemType
from planner.services.actions import ItemNotFound
from planner.services.dedupe import unique
from planner.text import importance, tone
from planner.text.similar import close_title
from planner.text.dates import fmt_day
from planner.topics import NON_PLAN_TOPICS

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
            await ctx.actions.postpone(item_id, (today - planned).days, actor="bot", background=True)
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
    line = f"{t + ' ' if t else ''}{importance.mark(item.meta)}{escape(one_line(item.title))}"
    if item.type == ItemType.DEADLINE:
        line += " (дедлайн)"
    if rolled:
        line += " <i>(перенесено без ответа)</i>"
    return line


def stuck_line(ctx: AppContext, item: Item) -> str:
    planned = planned_day(ctx, item)
    return f"{escape(one_line(item.title))}{f' — с {fmt_day(planned)}' if planned else ''}"


def _event_brief(ctx: AppContext, item: Item) -> str:
    t = hhmm(ctx, item)
    return f"{escape(one_line(item.title))}{f' {t}' if t else ''}"


async def forgotten(ctx: AppContext, day: date) -> list[Item]:
    """One-off events the bot added itself (no owner message) on `day` that the owner's plan lacks."""
    on_day = [i for _, i in await active_between(ctx, day, day + timedelta(days=1))]
    owner = [i for i in on_day if i.source_msg_id is not None]
    bot_made = [i for i in on_day if i.source_msg_id is None and not i.meta.get("rrule")
                and i.type == ItemType.EVENT and i.topic not in NON_PLAN_TOPICS  # a match is not to forget
                and i.meta.get("schedule_key") != "myitmo"]  # nor the regular timetable from my.itmo
    # Lenient on purpose: «матан» anywhere that day in the plan covers «матан (очно)» 10:00.
    return [i for i in bot_made if not any(close_title(i.title, o.title) for o in owner)]


def _started(ctx: AppContext, day: date, item: Item) -> bool:
    """The occurrence on `day` has begun by now (a series item carries the first occurrence's time)."""
    if item.start_at is None:
        return False
    at = time() if item.all_day else ctx.clock.local(item.start_at).time()
    return datetime.combine(day, at, tzinfo=ctx.clock.tz) <= ctx.clock.now()


async def _was(ctx: AppContext, events: list[Item]) -> list[str]:
    """«Было» parts: the owner's events and his teams' matches one by one, the rest of the ЛЧ as a count."""
    teams = await own_team_ids(ctx) if any(i.topic == "sport" for i in events) else set()
    parts = [_event_brief(ctx, i) for i in events if i.topic != "sport" or is_own(i, teams)]
    rest = sum(1 for i in events if i.topic == "sport" and not is_own(i, teams))
    if rest:
        parts.append(f"ЛЧ: {rest} {matches_word(rest)}")
    return parts


async def build_check(ctx: AppContext, day: date) -> Prompt | None:
    today = unique(ctx, [i for _, i in await active_between(ctx, day, day + timedelta(days=1))], one_day=True)
    # «Было» is the past: an event that has not started yet (a late match) did not happen.
    events = [i for i in today if i.type == ItemType.EVENT and _started(ctx, day, i)]
    todo = sorted((i for i in today if i.type != ItemType.EVENT and not i.meta.get("rrule") and i.id),
                  key=lambda i: importance.rank(i.meta))  # high first, low last; time order within a level
    missing = await forgotten(ctx, day + timedelta(days=1))
    mood = 0 if await ctx.kv.get("ask_mood") else None
    header = f"🌙 <b>Вечер, {fmt_day(day)}</b>"
    was = await _was(ctx, events)
    if was:
        header += "\nБыло: " + " · ".join(was)
    if todo:
        header += "\n\n" + await tone.said(ctx.kv, "evening_todo")
    footer = ""
    if missing:
        footer = "\n<b>Не забыли?</b> Завтра, а в твоём плане нет:\n" + "\n".join(
            f"• {_event_brief(ctx, i)}" for i in missing)
    offers = [Offer(i.id, "check", evening_line(ctx, i)) for i in todo if i.id]
    routine_todo = await routines.due_unmarked(ctx, day)
    offers += [Offer(i.id, "routine", "🔁 " + evening_line(ctx, i)) for i in routine_todo if i.id]
    if routine_todo and not todo:
        header += "\n\nРутины на сегодня — отметь, что сделано:"
    if not offers and not was and not missing and mood is None:
        return None
    return Prompt(kind="evening", day=day, header=header, offers=offers, footer=footer, mood=mood)


async def build_evening(ctx: AppContext, day: date) -> Prompt | None:
    """Today's active items (recurring series excluded: «Сделано» would close the whole series)."""
    if await ctx.kv.get("evening_check"):
        return await build_check(ctx, day)
    items = [i for _, i in await active_between(ctx, day, day + timedelta(days=1), recurring=False)
             if not i.meta.get("schedule_key")]  # classes from the timetable are not to-dos
    items.sort(key=lambda i: importance.rank(i.meta))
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
