"""Morning plan (morning_time, 10:00 by default; QuietTopics sends it to «бот», never to summary): «Главное» (his
high deeds: overdue, today's, deadlines up to 14 days; three lines and «и ещё N»), today's calendar, deadlines of the
next 3 days, the training of the day, then sections other features register in
ctx.morning_sections. Nothing to say -> nothing is sent."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.features.proactive.about import call_name
from planner.features.proactive.common import (
    Target,
    active_between,
    day_start,
    deliver_why,
    hhmm,
    left_text,
    matches_word,
    one_line,
)
from planner.features.proactive.deadlines import (
    DEADLINE_HORIZON,
    MAX_HORIZON,
    REPEAT_OFFSETS,
    high_offsets,
    is_test,
)
from planner.features.proactive.evening import rollover_unanswered
from planner.features.proactive.routines import status_on
from planner.services.agenda import DAY_TYPES, is_own, local_day, own_team_ids
from planner.models import Item, ItemStatus, ItemType
from planner.services.dedupe import unique
from planner.services.hints import MORNING_EMPTY_DAY
from planner.services.notify import QUEUED
from planner.text import importance
from planner.text.dates import fmt_day
from planner.text.ru import plural
from planner.text.similar import close_title
from planner.topics import NON_PLAN_TOPICS

if TYPE_CHECKING:
    from planner.cal.client import CalEvent
    from planner.context import AppContext

log = logging.getLogger(__name__)

GYM = "gym"
EMPTY = "На сегодня в плане пусто."
MAIN_LINES = 3  # «Главное»: the rest is a count
MORNING_DAY = "state:morning_day"  # the day (ISO) a morning plan was for, once it went out or waits in the outbox


def _item_line(ctx: AppContext, item: Item) -> str:
    t = hhmm(ctx, item)
    return f"• {t + ' ' if t else ''}{'🔁 ' if item.meta.get('routine') else ''}{escape(one_line(item.title))}"


def _event_line(ev: CalEvent, day: date) -> str:
    timed = not ev.all_day and ev.start.date() == day
    return f"• {ev.start:%H:%M} {escape(one_line(ev.summary))}" if timed else f"• {escape(one_line(ev.summary))}"


async def _calendar_lines(ctx: AppContext, day: date, skip_uids: set[str]) -> list[str] | None:
    """Lines from the calendar, or None when there is no calendar or it failed (fall back to items)."""
    if ctx.calendar_port is None:
        return None
    start = day_start(ctx, day)
    try:
        events = await ctx.calendar_port.events_between(start, start + timedelta(days=1))
    except Exception as exc:  # noqa: BLE001 - any calendar failure falls back to items
        log.warning("morning plan: calendar unavailable (%s), using items", type(exc).__name__)
        return None
    events = [e for e in events if e.uid not in skip_uids and not e.summary.startswith(("✓", "⚽"))]
    events.sort(key=lambda e: (not e.all_day, e.start, e.summary))
    kept: list[CalEvent] = []
    for ev in events:  # copies of one plan line, if any reached the calendar, are shown once
        if not any(k.start == ev.start and k.all_day == ev.all_day and close_title(k.summary, ev.summary)
                   for k in kept):
            kept.append(ev)
    return [_event_line(e, day) for e in kept]


async def deadlines_ahead(ctx: AppContext, day: date) -> list[tuple[Item, int]]:
    """Active deadlines due from `day` to `day` + DEADLINE_HORIZON, with days left."""
    found = await active_between(ctx, day, day + timedelta(days=DEADLINE_HORIZON + 1), types=(ItemType.DEADLINE,))
    found = [(d, i) for d, i in found  # an occurrence of a series already marked done is not due
             if not (i.meta.get("rrule") and i.id and await status_on(ctx.db, i.id, d) == "done")]
    kept = {id(i) for i in unique(ctx, [i for _, i in found])}
    return [(item, (d - day).days) for d, item in found if id(item) in kept]


async def important(ctx: AppContext, day: date) -> list[tuple[Item, int]]:
    """His high deeds with days left: overdue work first (the morning shows no other overdue), then today's and the
    deadlines up to the first day they are reminded, by date. Undated ones never: they are not reminded."""
    def high(item: Item) -> bool:
        return importance.rank(item.meta) == 0 and item.topic not in NON_PLAN_TOPICS
    found = [(i, (local_day(ctx, i.start_at) - day).days)
             for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE], types=DAY_TYPES, recurring=False,
                                            start_before=day_start(ctx, day))
             if i.start_at and i.type != ItemType.EVENT and high(i)]
    ahead = min(max(await high_offsets(ctx), default=DEADLINE_HORIZON), MAX_HORIZON)  # its first reminded day
    for d, item in await active_between(ctx, day, day + timedelta(days=ahead + 1)):
        if high(item) and (d == day or item.type == ItemType.DEADLINE) and not (
                item.meta.get("rrule") and item.id and await status_on(ctx.db, item.id, d) == "done"):
            found.append((item, (d - day).days))
    first: dict[int | None, tuple[Item, int]] = {}
    for item, left in found:  # a series once, at its nearest occurrence
        first.setdefault(item.id, (item, left))
    return list(first.values())


def _main_line(ctx: AppContext, item: Item, left: int, day: date) -> str:
    when = left_text(left) if left <= 1 else f"{left_text(left)}, {fmt_day(day + timedelta(days=left))}"
    t = hhmm(ctx, item) if left >= 0 else None
    at = (f" до {t}" if item.type == ItemType.DEADLINE else f", {t}") if t else ""
    return f"• {importance.mark(item.meta)}{escape(one_line(item.title))} — {when}{at}"


def main_section(ctx: AppContext, found: list[tuple[Item, int]], day: date) -> str:
    lines = [_main_line(ctx, i, left, day) for i, left in found[:MAIN_LINES]]
    rest = len(found) - MAIN_LINES
    if rest > 0:
        lines.append(f"и ещё {rest} {plural(rest, 'важное', 'важных', 'важных')} → /dd важное")
    return "<b>Главное</b>\n" + "\n".join(lines)


async def trainings_on(ctx: AppContext, day: date) -> list[Item]:
    return unique(ctx, [i for _, i in await active_between(ctx, day, day + timedelta(days=1)) if i.topic == GYM],
                  one_day=True)


async def sport_lines(ctx: AppContext, day: date) -> list[str]:
    """His teams' matches one per line; the rest of the Champions League as one counted line."""
    matches = unique(ctx, [i for _, i in await active_between(ctx, day, day + timedelta(days=1))
                           if i.topic == "sport"], one_day=True)
    teams = await own_team_ids(ctx)
    own = [i for i in matches if is_own(i, teams)]
    own.sort(key=lambda i: hhmm(ctx, i) or "")
    lines = [_item_line(ctx, i) for i in own]
    rest = len(matches) - len(own)
    if rest:
        lines.append(f"• ⚽ ЛЧ: {'ещё ' if own else ''}{rest} {matches_word(rest)}")
    return lines


async def _tests_to_revise(ctx: AppContext, day: date) -> list[str]:
    """A test (кр, экзамен…) is an event, so no deadline post has it; the morning says «пора повторять»."""
    lines = []
    for left in REPEAT_OFFSETS:
        for due, item in await active_between(ctx, day + timedelta(days=left), day + timedelta(days=left + 1),
                                              types=(ItemType.EVENT,)):
            if is_test(item) and item.topic not in NON_PLAN_TOPICS:
                lines.append(f"• {escape(one_line(item.title))} — {left_text(left)}, {fmt_day(due)}")
    return lines


async def _gym_name(ctx: AppContext, day: date) -> str | None:
    """The day's name from his plan of the gym («грудь / верх»), when he has one."""
    for view in ctx.gym_views:
        try:
            if name := await view(ctx, day, False):
                return name
        except Exception:  # a broken plan never takes the morning plan down
            log.exception("morning: gym name failed")
    return None


async def build_morning(ctx: AppContext, day: date) -> str | None:
    """HTML text of the morning plan for `day`, or None when every section is empty."""
    main = await important(ctx, day)
    main_ids = {i.id for i, _ in main[:MAIN_LINES]}  # said in «Главное», not again below
    deadlines = [(i, left) for i, left in await deadlines_ahead(ctx, day) if i.id not in main_ids]
    trainings = await trainings_on(ctx, day)
    shown = [i for i, _ in deadlines] + trainings + [i for i, _ in main[:MAIN_LINES]]
    shown_ids = {i.id for i in shown if i.id is not None}

    sections: list[str] = [main_section(ctx, main, day)] if main else []
    # Deadlines and trainings have their own sections (their twins too, hence by kind, not by id).
    today_items = [i for _, i in await active_between(ctx, day, day + timedelta(days=1))
                   if i.id not in shown_ids and i.type != ItemType.DEADLINE and i.topic != GYM
                   and i.topic not in NON_PLAN_TOPICS]
    today_lines = await _calendar_lines(ctx, day, {i.calendar_uid for i in shown if i.calendar_uid})
    if today_lines is None:
        items = unique(ctx, today_items, one_day=True)
        items.sort(key=lambda i: (not i.all_day, hhmm(ctx, i) or ""))
        today_lines = [_item_line(ctx, i) for i in items]
    # The calendar mirrors today's items, so they count as shown either way; sections skip all of these.
    shown_ids |= {i.id for i in today_items if i.id is not None}
    try:
        today_lines += await sport_lines(ctx, day)
    except Exception:  # a broken sport setting never takes the morning plan down
        log.exception("morning: sport lines failed")
    if today_lines:
        sections.append("<b>Сегодня</b>\n" + "\n".join(today_lines))
    if deadlines:
        lines = []
        for item, left in deadlines:
            due = day + timedelta(days=left)  # the occurrence, not the start of a series
            when = left_text(left) if left <= 1 else f"{left_text(left)}, {fmt_day(due)}"
            t = hhmm(ctx, item)
            repeat = " · пора повторять" if left in REPEAT_OFFSETS and is_test(item) else ""
            lines.append(f"• {escape(one_line(item.title))} — {when}{f' до {t}' if t else ''}{repeat}")
        sections.append("<b>Дедлайны</b>\n" + "\n".join(lines))
    revise = await _tests_to_revise(ctx, day)
    if revise:
        sections.append("<b>Пора повторять</b>\n" + "\n".join(revise))
    if trainings:
        lines = [_item_line(ctx, i) for i in trainings]
        if name := await _gym_name(ctx, day):
            lines[0] += f" — {escape(name)}"  # only the day's name: the list is /gym's
        sections.append("<b>Тренировка</b>\n" + "\n".join(lines))
    for provider in ctx.morning_sections:
        try:
            extra = await provider(ctx, day, frozenset(shown_ids))
        except Exception:
            log.exception("morning section %s failed", getattr(provider, "__name__", provider))
            continue
        if extra and extra.strip():
            sections.append(extra.strip())
    if not sections:
        return None
    name = await call_name(ctx)  # a guest's answer in the wizard (about.py); the owner has none
    head = f"{escape(name)}, план" if name else "План"
    return f"☀️ <b>{head} на {fmt_day(day)}</b>\n\n" + "\n\n".join(sections)


async def run_morning(ctx: AppContext, target: Target | None = None) -> int | None:
    """Scheduled run (target=None) also auto-rolls last evening's unanswered items, so they show up today.
    An empty plan is not sent proactively; /today answers with a short "пусто"."""
    if target is None:
        await rollover_unanswered(ctx)
    text = await build_morning(ctx, ctx.clock.today())
    if text is None:
        if target is None:
            await ctx.kv.set(MORNING_EMPTY_DAY, ctx.clock.today().isoformat())
            return None
        text = EMPTY
    sent, why = await deliver_why(ctx, "morning", text, target=target)
    if sent or why == QUEUED:  # waits in the outbox: that text already holds what it says
        if target is None:  # not an answer to /today: this day has its morning, the job sends no second one
            await ctx.kv.set(MORNING_DAY, ctx.clock.today().isoformat())
        for hook in ctx.morning_delivered:
            try:
                await hook(ctx, ctx.clock.today())
            except Exception:
                log.exception("morning_delivered hook %s failed", getattr(hook, "__name__", hook))
    if sent and target is None:  # the scheduled brief carries a sticker from the ping_stickers pack, if set
        from planner.services.stickers import send_random

        await send_random(ctx, chat_id=sent[0], thread_id=await ctx.topics.thread_for("summary"),
                          morning=True)
    return sent[1] if sent else None

