"""Deadline reminders (10:05): due in 7/3/1/0 days, snoozed for today or picked by ctx.reminder_rules; a high
deadline also at 14 and 2 days, a low one only the day before and on the day.
All of one day go out as ONE message with Сделано / Завтра / +3 дн per item. Deadlines the morning plan
already lists (today and the next DEADLINE_HORIZON days) are not sent a second time five minutes later."""

from __future__ import annotations

import logging
from collections.abc import Collection
from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.features.proactive import routines, store
from planner.features.proactive.common import Target, active_between, hhmm, left_text, one_line, planned_day
from planner.features.proactive.prompts import send_prompt
from planner.features.proactive.store import Offer, Prompt
from planner.models import Item, ItemStatus, ItemType
from planner.text import importance
from planner.text.dates import fmt_day
from planner.text.deadlines import names_test

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

DEADLINE_HORIZON = 3  # days ahead the morning plan lists deadlines, inclusive
HORIZON_DAYS = 30  # reminder rules may pick any day before the deadline, so look this far ahead
MAX_HORIZON = 366  # a raw offset stored past the /settings rule must not overflow a date
REPEAT_OFFSETS = (7, 3)  # «пора повторять» for tests (кр) a week and three days before
HIGH_OFFSETS = frozenset({14, 7, 3, 2, 1, 0})  # important_offsets' default
LOW_OFFSETS = frozenset({1, 0})  # «не горит»: the day before and the day, nothing else


def is_test(item: Item) -> bool:
    """Контрольная: «кр», «контрольн…», экзамен, зачёт, коллоквиум or летучка in the title or subject."""
    return names_test(f"{item.title} {item.subject or ''}")


def level_rule(item: Item, left: int, high: Collection[int] = HIGH_OFFSETS) -> bool | None:
    """The level's days: a low deadline only on its days (no other rule adds one), a high one on its days (high:
    the setting important_offsets) on top of whatever the other rules and deadline_offsets say."""
    if importance.is_low(item.meta):
        return left in LOW_OFFSETS
    if importance.rank(item.meta) == 0 and left in high:
        return True
    return None


async def high_offsets(ctx: AppContext) -> set[int]:
    """His important_offsets as ints; junk is ignored like deadline_offsets'."""
    return _offsets(await ctx.kv.get("important_offsets"))


async def _rule_verdict(ctx: AppContext, item: Item, due: date, today: date, high: set[int]) -> bool | None:
    if importance.is_low(item.meta):
        return level_rule(item, (due - today).days)
    for rule in ctx.reminder_rules:
        try:
            verdict = await rule(ctx, item, due, today)
        except Exception:
            log.exception("reminder rule failed for item %s", item.id)
            continue
        if verdict is not None:
            return verdict
    return level_rule(item, (due - today).days, high)


def _offsets(raw: object) -> set[int]:
    """deadline_offsets as ints; junk typed into /settings is ignored instead of breaking the job."""
    found: set[int] = set()
    for value in raw if isinstance(raw, list) else []:
        try:
            found.add(int(value))
        except (TypeError, ValueError):
            continue
    return found


async def due_deadlines(ctx: AppContext, today: date) -> list[tuple[Item, int]]:
    """(item, days left) to remind about today. A snooze always wins; then the first rule that answers
    True/False; otherwise the default rule: days left is one of the deadline_offsets setting.
    Recurring deadlines count from their next occurrence."""
    offsets = _offsets(await ctx.kv.get("deadline_offsets"))
    high = await high_offsets(ctx)
    snoozed = await store.snoozed_on(ctx.db, today)
    due_on: dict[int, tuple[Item, date]] = {}
    # an offset of 45 days must still fire; a raw huge one is cut at MAX_HORIZON
    horizon = min(max(HORIZON_DAYS, max(offsets | high, default=0) + 1), MAX_HORIZON)
    for day, item in await active_between(ctx, today, today + timedelta(days=horizon + 1),
                                          types=(ItemType.DEADLINE,)):
        if item.id is None:
            continue
        if item.meta.get("rrule") and await routines.status_on(ctx.db, item.id, day) == "done":
            continue  # this occurrence of a series is already done: remind about the next one
        due_on.setdefault(item.id, (item, day))  # sorted by day: the next occurrence wins
    for item_id in snoozed - set(due_on):
        item = await ctx.items.get(item_id)
        if item is not None and item.status == ItemStatus.ACTIVE and item.type == ItemType.DEADLINE:
            due_on[item_id] = (item, planned_day(ctx, item) or today)

    due: list[tuple[Item, int]] = []
    for item_id, (item, day) in due_on.items():
        left = (day - today).days
        if item_id in snoozed:
            remind = True
        else:
            verdict = await _rule_verdict(ctx, item, day, today, high)
            remind = verdict if verdict is not None else left in offsets
        if remind:
            due.append((item, left))
    due.sort(key=lambda p: (p[1], hhmm(ctx, p[0]) or "", p[0].id or 0))
    return due


def beyond_morning(due: list[tuple[Item, int]]) -> list[tuple[Item, int]]:
    return [(item, left) for item, left in due if left > DEADLINE_HORIZON]


def deadline_line(ctx: AppContext, item: Item, left: int, today: date) -> str:
    due = today + timedelta(days=left)
    t = hhmm(ctx, item)
    name = f"{importance.mark(item.meta)}{escape(one_line(item.title))}"
    line = f"<b>{name}</b> — {fmt_day(due, today)}{f' до {t}' if t else ''}, {left_text(left)}"
    if left in REPEAT_OFFSETS and is_test(item):
        line += " · пора повторять"
    return line


async def build_deadlines(ctx: AppContext, today: date, *, skip_morning: bool = False) -> Prompt | None:
    due = await due_deadlines(ctx, today)
    if skip_morning:
        from planner.features.proactive.morning import MAIN_LINES, important  # morning imports this module

        named = {i.id for i, _ in (await important(ctx, today))[:MAIN_LINES]}  # «Главное» said them by name
        due = [(i, left) for i, left in beyond_morning(due) if i.id not in named]
    if not due:
        return None
    offers = [Offer(item.id, "deadline", deadline_line(ctx, item, left, today)) for item, left in due if item.id]
    return Prompt(kind="deadlines", day=today, header="⏰ <b>Дедлайны</b>", offers=offers)


async def run_deadlines(ctx: AppContext, target: Target | None = None, *, skip_morning: bool = False) -> int | None:
    """skip_morning: the scheduled run right after the morning plan leaves out what it already listed."""
    today = ctx.clock.today()
    await store.purge_snoozes(ctx.db, today)
    prompt = await build_deadlines(ctx, today, skip_morning=skip_morning)
    if prompt is None:
        return None
    return await send_prompt(ctx, prompt, target)
