"""Study topic: subject -> labs and homework with stages, the ITMO-day morning list and reminder rule."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.models import Item, ItemStatus, ItemType, stage_label
from planner.services import subjects
from planner.text.study import is_myitmo
from planner.text.study_query import parse_study_query
from planner.text.subjects import named_in
from planner.text.links import item_title_html
from planner.text.dates import fmt_day, weekday_index

if TYPE_CHECKING:
    from planner.context import AppContext

ROLE = "itmo"
NO_SUBJECT = "без предмета"
EMPTY_SUBJECTS = ("", "null", "none")  # the model now and then returns null as a string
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


def _line(item: Item, today: date, tz) -> str:  # ZoneInfo
    parts = [item_title_html(item)]
    stage = stage_label(item.stage) if item.stage else None
    if stage:
        parts.append(stage)
    if item.start_at is not None:
        parts.append(f"до {fmt_day(item.start_at.astimezone(tz), today)}")
    mark = "❔ " if item.status == ItemStatus.PROPOSED else ""
    return f"• {mark}" + " · ".join(parts)


def _subject_of(item: Item, names: Sequence[str], glossary: Mapping[str, str]) -> str:
    """The item's subject as one of his («стата», «статистика» → the my.itmo name), else as it is written."""
    raw = " ".join((item.subject or "").split())
    if raw.lower() in EMPTY_SUBJECTS:
        return NO_SUBJECT
    exact = [n for n in names if n.lower() == raw.lower()]
    return exact[0] if exact else named_in(raw, names, glossary) or raw


def group_lines(items: list[Item], today: date, tz, *, names: Sequence[str] = (),  # tz: ZoneInfo
                glossary: Mapping[str, str] | None = None, shorts: Mapping[str, str] | None = None,
                classes: Mapping[str, datetime] | None = None) -> list[str]:
    """Items grouped by his subject: named as he writes it (shorts) with its next class,
    the group with the nearest deadline first, 'без предмета' last; each group sorted by due date."""
    groups: dict[str, list[Item]] = {}
    for item in items:
        groups.setdefault(_subject_of(item, names, glossary or {}), []).append(item)

    def due(i: Item) -> tuple:
        return (i.start_at is None, i.start_at or datetime.min.replace(tzinfo=tz), i.id or 0)

    lines: list[str] = []
    for subject in sorted(groups, key=lambda s: (s == NO_SUBJECT, min(due(i)[:2] for i in groups[s]), s.lower())):
        head = f"<b>{escape((shorts or {}).get(subject, subject))}</b>"
        if (at := (classes or {}).get(subject)) is not None:
            local = at.astimezone(tz)
            head += f" · пара {fmt_day(local, today)} {local:%H:%M}"
        lines.append(head)
        lines += [_line(i, today, tz) for i in sorted(groups[subject], key=due)]
    return lines


async def next_classes(ctx: AppContext) -> dict[str, datetime]:
    """Each subject's next my.itmo class still ahead."""
    out: dict[str, datetime] = {}
    for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE], start_from=ctx.clock.now()):
        if is_myitmo(i) and i.start_at is not None:
            name = subjects.name_of(i.title)
            out[name] = min(out.get(name, i.start_at), i.start_at)
    return out


async def overview(ctx: AppContext) -> str:
    items = [i for i in await open_study_items(ctx) if i.type != ItemType.EVENT]  # labs and homework, not classes
    if not items:
        return "🎓 По вузу всё закрыто."
    lines = ["🎓 <b>ИТМО: открытое</b>"] + group_lines(
        items, ctx.clock.today(), ctx.clock.tz, names=await subjects.names(ctx), glossary=await ctx.glossary.all(),
        shorts=await subjects.shorts(ctx), classes=await next_classes(ctx))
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


async def subject_view(ctx: AppContext, arg: str) -> str:
    """/subj яз: one subject of his — as he writes it, its name, its next class, its open work by date
    No argument: /itmo; an unknown one: his subjects."""
    if not arg.strip():
        return await overview(ctx)
    names, glossary, shorts = await subjects.names(ctx), await ctx.glossary.all(), await subjects.shorts(ctx)
    asked = parse_study_query(arg, ctx.clock.today(), names, glossary)
    if asked.subject is None or asked.rest:
        return "Нет такого предмета. Есть: " + (", ".join(escape(shorts.get(n, n)) for n in names) or "—")
    name, today, tz = asked.subject, ctx.clock.today(), ctx.clock.tz
    lines = [f"<b>{escape(shorts.get(name, name))}</b>" + (f" — {escape(name)}" if shorts.get(name, name) != name
                                                           else "")]
    if (at := (await next_classes(ctx)).get(name)) is not None:
        local = at.astimezone(tz)
        lines.append(f"Пара: {fmt_day(local, today)} {local:%H:%M}")
    work = [i for i in await open_study_items(ctx) if i.type != ItemType.EVENT
            and _subject_of(i, names, glossary) == name]
    work.sort(key=lambda i: (i.start_at is None, i.start_at or datetime.min.replace(tzinfo=tz), i.id or 0))
    lines += [_line(i, today, tz) for i in work] or ["открытого нет"]
    return "\n".join(lines)


async def morning_section(ctx: AppContext, day: date, shown: frozenset[int] = frozenset()) -> str | None:
    """On the ITMO day: one line of the open study tasks the plan above does not show yet (`shown`, no
    classes, no stages, no subjects — the full list is /itmo)."""
    if day.weekday() != await lab_weekday(ctx):
        return None
    items = [i for i in await open_study_items(ctx)
             if i.type in (ItemType.TASK, ItemType.DEADLINE) and i.id not in shown
             and i.start_at is not None and i.status == ItemStatus.ACTIVE]
    if not items:
        return None
    items.sort(key=lambda i: (i.start_at is None, i.start_at or 0, i.id or 0))
    titles = [item_title_html(i, limit=40) for i in items[:LAB_LINE_MAX]]
    if len(items) > LAB_LINE_MAX:
        titles.append(f"ещё {len(items) - LAB_LINE_MAX}")
    return "🎓 <b>Лабы:</b> " + " · ".join(titles)


def last_itmo_day_before(due: date, itmo_wd: int) -> date:
    """The closest ITMO day strictly before the due date."""
    back = (due.weekday() - itmo_wd) % 7 or 7
    return due - timedelta(days=back)


async def reminder_rule(ctx: AppContext, item: Item, due: date, today: date) -> bool | None:
    """A study deadline that falls between ITMO days is also reminded on the last ITMO day before it.

    Returns True on that day and None otherwise, so the default offsets (7/3/1/0 days) keep working;
    deadlines on an ITMO day itself are left to the default rule.
    """
    if item.topic != ROLE or not item.is_open:
        return None
    wd = await itmo_weekday(ctx)
    if due.weekday() == wd:
        return None
    return True if today == last_itmo_day_before(due, wd) else None
