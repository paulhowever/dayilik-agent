"""Gym: countdown to the goal date, «тренировка выполнена», weekly stats and a recurring plan."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.features.links.common import item_title_html, week_monday
from planner.models import Item, ItemStatus, ItemType, PlanEventKind
from planner.services.agenda import day_start, occurrence_starts, occurrences, trainings_done
from planner.services.bus import ItemEvent
from planner.text.dates import WEEKDAY_KEYS, WEEKDAY_SHORT, fmt_day, parse_time_input, weekday_index
from planner.text.repeat import BYDAY

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

ROLE = "gym"
TRAINING_TYPES = (ItemType.EVENT, ItemType.TASK)
PLAN_TITLE = "Тренировка"
DONE_BUTTON = "l:gym:done"
REOPEN_ACTION = "training_done"


def is_training(item: Item) -> bool:
    return item.topic == ROLE and item.type in TRAINING_TYPES


async def goal_date(ctx: AppContext) -> date | None:
    raw = await ctx.kv.get("gym_goal_date")
    try:
        return date.fromisoformat(str(raw)) if raw else None
    except ValueError:
        return None


def countdown_text(goal: date | None, today: date) -> str:
    if goal is None:
        return "Цель не задана: /settings gym_goal_date 2026-12-31"
    left = (goal - today).days
    if left > 0:
        return f"До цели ({fmt_day(goal, today)}): {left} дн."
    if left == 0:
        return f"Сегодня день цели ({fmt_day(goal, today)})."
    return f"Цель ({fmt_day(goal, today)}) позади."


async def trainings_between(ctx: AppContext, start: date, end: date) -> list[tuple[datetime, Item]]:
    """Occurrences of active or done gym trainings in [start, end), recurring plans expanded."""
    statuses, types = (ItemStatus.ACTIVE, ItemStatus.DONE), (ItemType.EVENT, ItemType.TASK)
    items = await ctx.items.query(statuses=statuses, types=types, topic=ROLE, start_from=day_start(ctx, start),
                                  start_before=day_start(ctx, end), recurring=False)
    items += await ctx.items.recurring(statuses, types=types, topic=ROLE)
    found: list[tuple[datetime, Item]] = []
    for item in items:
        found += [(when, item) for when in occurrence_starts(ctx, item, start, end)]
    return sorted(found, key=lambda pair: (pair[0], pair[1].id or 0))


async def week_stats(ctx: AppContext, today: date) -> tuple[int, int]:
    monday = week_monday(today)
    end = monday + timedelta(days=7)
    planned = len(await trainings_between(ctx, monday, end))
    return await trainings_done(ctx, monday, end), planned


def _today_lines(pairs: list[tuple[datetime, Item]]) -> list[str]:
    lines = []
    for when, item in pairs:
        t = "" if item.all_day else f"{when:%H:%M} "
        lines.append(f"• {t}{item_title_html(item)}")
    return lines


async def overview(ctx: AppContext) -> tuple[str, InlineKeyboardMarkup]:
    today = ctx.clock.today()
    done, planned = await week_stats(ctx, today)
    lines = [f"💪 {countdown_text(await goal_date(ctx), today)}", f"Неделя: {done} из {planned} тренировок"]
    todays = await trainings_between(ctx, today, today + timedelta(days=1))
    if todays:
        lines += ["Сегодня:"] + _today_lines(todays)
    for view in ctx.gym_views:  # his plan's block of the day, when he has sent one
        try:
            block = await view(ctx, today, True)
        except Exception:  # the plan's block never takes the week's count down
            log.exception("gym view failed")
            continue
        if block:
            lines.append(block)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Тренировка выполнена",
                                                                      callback_data=DONE_BUTTON)]])
    return "\n".join(lines), kb


async def morning_section(ctx: AppContext, day: date, shown: frozenset[int] = frozenset()) -> str | None:
    """On gym days (or days with a planned training): the countdown to the goal date (the week's count is in /gym).

    The proactive morning plan already lists today's training items, so they are not repeated here.
    """
    todays = await trainings_between(ctx, day, day + timedelta(days=1))
    gym_days = {str(d).lower() for d in (await ctx.kv.get("gym_days") or [])}
    if not todays and WEEKDAY_KEYS[day.weekday()] not in gym_days:
        return None
    goal = await goal_date(ctx)
    # After the goal date (or without one) there is nothing to count down: the section stays quiet.
    lines = [f"💪 {countdown_text(goal, day)}"] if goal is not None and goal >= day else []
    if not todays:
        lines.append("💪 Сегодня день тренировки, время не задано." if not lines else
                     "Сегодня день тренировки, время не задано.")
    return "\n".join(lines) or None


async def _training_done_today(ctx: AppContext, day: date) -> bool:
    value = await ctx.db.fetchval(
        "SELECT COUNT(*) FROM plan_events WHERE kind = 'training_done' AND planned_for = ?", (day.isoformat(),)
    )
    return bool(value)


async def mark_done(ctx: AppContext) -> str:
    """The «Тренировка выполнена» button: one training_done fact per day."""
    today = ctx.clock.today()
    if await _training_done_today(ctx, today):
        return "Сегодня уже отмечено"
    todays = await trainings_between(ctx, today, today + timedelta(days=1))
    item_id = todays[0][1].id if todays else None
    await ctx.plan_events.add(PlanEventKind.TRAINING_DONE, item_id, today)
    return "Тренировка засчитана"


async def on_item_event(ctx: AppContext, event: ItemEvent) -> None:
    """Done on a gym training -> training_done; a recurring plan stays active for the next sessions."""
    item = event.item
    if event.kind == "occurrence_done" and is_training(item):  # a struck training line of a series
        today = ctx.clock.today()
        # the struck line is the latest occurrence up to today (the event carries no day of its own)
        days = occurrences(ctx, item, today - timedelta(days=7), today + timedelta(days=1))
        await ctx.plan_events.add(PlanEventKind.TRAINING_DONE, item.id, days[-1] if days else today)
        return
    if event.kind != "done" or not is_training(item) or item.status != ItemStatus.DONE:
        return
    today = ctx.clock.today()
    if item.meta.get("rrule"):
        await ctx.plan_events.add(PlanEventKind.TRAINING_DONE, item.id, today)
        assert item.id is not None
        status = event.before.status if event.before is not None else ItemStatus.ACTIVE
        await ctx.actions.update(item.id, actor="bot", action=REOPEN_ACTION, group_id=event.group_id, status=status)
        return
    planned = ctx.clock.local(item.start_at).date() if item.start_at else today
    await ctx.plan_events.add(PlanEventKind.TRAINING_DONE, item.id, planned)


# --- /gym_plan ------------------------------------------------------------------


@dataclass
class GymPlan:
    weekdays: list[int]
    at: time | None


class PlanError(ValueError):
    pass


async def parse_plan_args(ctx: AppContext, args: str) -> GymPlan:
    """'вт,чт 19:00' -> weekdays and time; days default to the gym_days setting, no time = all day."""
    weekdays: list[int] = []
    at: time | None = None
    for token in re.split(r"[\s,;]+", args.strip().lower()):
        if not token or token in ("в", "во"):
            continue
        wd = weekday_index(token)
        if wd is not None:
            weekdays.append(wd)
            continue
        ti = parse_time_input(token)
        if ti is not None and ti.start is not None:
            at = ti.start
            continue
        raise PlanError(token)
    if not weekdays:
        weekdays = [wd for d in (await ctx.kv.get("gym_days") or []) if (wd := weekday_index(str(d))) is not None]
    if not weekdays:
        raise PlanError("дни")
    return GymPlan(sorted(set(weekdays)), at)


def plan_rrule(plan: GymPlan, goal: date | None, first: date) -> str:
    rule = "FREQ=WEEKLY;BYDAY=" + ",".join(BYDAY[d] for d in plan.weekdays)
    if goal is not None and goal >= first:
        # RFC 5545: UNTIL is a DATE for all-day series and UTC for timed ones.
        rule += f";UNTIL={goal:%Y%m%d}" if plan.at is None else f";UNTIL={goal:%Y%m%d}T235959Z"
    return rule


async def create_plan(ctx: AppContext, args: str, *, source: tuple[int, int, int | None] | None = None) -> str:
    """One recurring weekly training event until the goal date; a previous plan is dropped."""
    try:
        plan = await parse_plan_args(ctx, args)
    except PlanError as exc:
        return f"Не понял «{exc}». Пример: /gym_plan вт,чт 19:00"
    today = ctx.clock.today()
    first = next(today + timedelta(days=i) for i in range(7) if (today + timedelta(days=i)).weekday() in plan.weekdays)
    goal = await goal_date(ctx)
    for old in await ctx.items.open_items(ROLE):
        if old.meta.get("gym_plan") and old.id is not None:
            await ctx.actions.drop(old.id, actor="user")
    draft = Item(
        type=ItemType.EVENT, title=PLAN_TITLE, topic=ROLE,
        start_at=datetime.combine(first, plan.at or time(), tzinfo=ctx.clock.tz),
        all_day=plan.at is None,
        meta={"rrule": plan_rrule(plan, goal, first), "gym_plan": True},
    )
    if source is not None:
        draft.source_chat_id, draft.source_msg_id, draft.source_thread_id = source
    (created,) = await ctx.actions.propose([draft], actor="user")
    assert created.id is not None
    await ctx.actions.accept(created.id, actor="user")
    days = ", ".join(WEEKDAY_SHORT[d] for d in plan.weekdays)
    when = f" в {plan.at:%H:%M}" if plan.at else ""
    until = f" до {fmt_day(goal, today)}" if goal is not None and goal >= first else ""
    cal = " В календаре." if ctx.calendar.enabled else ""
    return f"💪 Тренировки: {days}{when}{until}, первая — {fmt_day(first, today)}.{cal}"
