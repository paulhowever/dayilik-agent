"""Study topic: subject -> labs and homework with stages, the ITMO-day morning list and reminder rule."""

from __future__ import annotations

from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.features.links.common import item_title_html, stage_label
from planner.models import Item, ItemStatus, ItemType
from planner.text.dates import fmt_day, weekday_index

if TYPE_CHECKING:
    from planner.context import AppContext

ROLE = "itmo"
NO_SUBJECT = "без предмета"
EMPTY_SUBJECTS = ("", "null", "none")  # the model now and then returns null as a string
SHOWN_AHEAD = 3
DEFAULT_ITMO_DAY = 0  # Monday
TEXT_LIMIT = 3800  # Telegram allows 4096; a longer /itmo is not sent at all
LAB_LINE_MAX = 12  # titles in the morning «Лабы:» line, the rest is counted


async def itmo_weekday(ctx: AppContext) -> int:
    """Setting itmo_day ('tue', or 'вт' if Rhythm writes Russian) -> weekday index."""
    raw = await ctx.kv.get("itmo_day")
    wd = weekday_index(str(raw)) if raw is not None else None
    return DEFAULT_ITMO_DAY if wd is None else wd


async def lab_weekday(ctx: AppContext) -> int:
    """The day labs are done (setting lab_day, which Rhythm moves), else the ITMO day."""
    raw = await ctx.kv.get("lab_day")
    wd = weekday_index(str(raw)) if raw else None
    return await itmo_weekday(ctx) if wd is None else wd


async def open_study_items(ctx: AppContext) -> list[Item]:
    return await ctx.items.query(statuses=[ItemStatus.PROPOSED, ItemStatus.ACTIVE], topic=ROLE)


def _line(item: Item, today: date, tz) -> str:  # noqa: ANN001 - ZoneInfo
    parts = [item_title_html(item)]
    stage = stage_label(item)
    if stage:
        parts.append(stage)
    if item.start_at is not None:
        parts.append(f"до {fmt_day(item.start_at.astimezone(tz), today)}")
    mark = "❔ " if item.status == ItemStatus.PROPOSED else ""
    return f"• {mark}" + " · ".join(parts)


def group_lines(items: list[Item], today: date, tz) -> list[str]:  # noqa: ANN001 - ZoneInfo
    groups: dict[str, list[Item]] = {}
    for item in items:
        subject = (item.subject or "").strip()
        groups.setdefault(NO_SUBJECT if subject.lower() in EMPTY_SUBJECTS else subject, []).append(item)
    lines: list[str] = []
    for subject in sorted(groups, key=lambda s: (s == NO_SUBJECT, s.lower())):
        lines.append(f"<b>{escape(subject)}</b>")
        group = sorted(groups[subject], key=lambda i: (i.start_at is None, i.start_at or 0, i.id or 0))
        lines += [_line(i, today, tz) for i in group]
    return lines


async def overview(ctx: AppContext) -> str:
    items = [i for i in await open_study_items(ctx) if i.type != ItemType.EVENT]  # labs and homework, not classes
    if not items:
        return "🎓 По вузу всё закрыто."
    lines = ["🎓 <b>ИТМО: открытое</b>"] + group_lines(items, ctx.clock.today(), ctx.clock.tz)
    if any(i.status == ItemStatus.PROPOSED for i in items):
        lines.append("❔ — карточка ещё не принята")
    text = "\n".join(lines)
    if len(text) <= TEXT_LIMIT:
        return text
    kept: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > TEXT_LIMIT - 40:
            break
        kept.append(line)
        size += len(line) + 1
    rest = sum(line.startswith("•") for line in lines[len(kept):])
    return "\n".join(kept + [f"…и ещё {rest}"])


def _shown_above(item: Item, day: date, tz) -> bool:  # noqa: ANN001 - ZoneInfo
    if item.start_at is None:
        return False
    left = (item.start_at.astimezone(tz).date() - day).days
    return left == 0 or (item.type == ItemType.DEADLINE and 0 <= left <= SHOWN_AHEAD)


async def morning_section(ctx: AppContext, day: date) -> str | None:
    if day.weekday() != await lab_weekday(ctx):
        return None
    tz = ctx.clock.tz
    items = [i for i in await open_study_items(ctx)
             if i.type in (ItemType.TASK, ItemType.DEADLINE) and not _shown_above(i, day, tz)]
    if not items:
        return None
    items.sort(key=lambda i: (i.start_at is None, i.start_at or 0, i.id or 0))
    shown = [item_title_html(i, limit=40) for i in items[:LAB_LINE_MAX]]
    if len(items) > LAB_LINE_MAX:
        shown.append(f"ещё {len(items) - LAB_LINE_MAX}")
    return "🎓 <b>Лабы:</b> " + " · ".join(shown)


def last_itmo_day_before(due: date, itmo_wd: int) -> date:
    """The closest ITMO day strictly before the due date."""
    back = (due.weekday() - itmo_wd) % 7 or 7
    return due - timedelta(days=back)


async def reminder_rule(ctx: AppContext, item: Item, today: date) -> bool | None:
    """A study deadline that falls between ITMO days is also reminded on the last ITMO day before it.

    Returns True on that day and None otherwise, so the default offsets (7/3/1/0 days) keep working;
    deadlines on an ITMO day itself are left to the default rule.
    """
    if item.topic != ROLE or item.start_at is None or not item.is_open:
        return None
    due = ctx.clock.local(item.start_at).date()
    wd = await itmo_weekday(ctx)
    if due.weekday() == wd:
        return None
    return True if today == last_itmo_day_before(due, wd) else None
