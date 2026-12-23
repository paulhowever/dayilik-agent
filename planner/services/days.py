"""Another person's /day and /week: his own items day by day, drawn by code.
by_day and line are the one renderer of items by day, the summary post's too (features/board).

A feature adds its lines of a day through ctx.day_sections (study: the group's classes and work, once he joined
it). Items without a date are not listed here: they are /dd's and the answers'.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from html import escape, unescape
from typing import TYPE_CHECKING, Any

from planner.models import ItemStatus, ItemType
from planner.services.agenda import DAY_TYPES, active_between, hhmm, local_day
from planner.services.dedupe import unique
from planner.text import importance
from planner.text.dates import fmt_day
from planner.topics import IGNORED_ROLES, NON_PLAN_TOPICS

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import Item

EMPTY = "пусто"
DAY = 2  # /day: today and tomorrow
WEEK = 7  # /week: seven days from today
MAX_CHARS = 3900  # one Telegram message is 4096 characters; a busy week is cut at whole lines below that
MORE = "…и ещё дела — не влезли в одно сообщение"
KINDS = {"itmo": "Учёба", "work": "Работа", "gym": "Зал"}  # the card's kind of a deed, by its topic


def line(ctx: AppContext, item: Item, title: str | None = None) -> str:
    """«• 15:00 ⏳ ! отчёт»: the time, the deadline's mark, «!» of a high deed, the title (HTML of the caller, the
    escaped title by default)."""
    t = hhmm(ctx, item)
    mark = ("⏳ " if item.type == ItemType.DEADLINE else "") + importance.mark(item.meta)
    return f"• {t + ' ' if t else ''}{mark}{title or escape(' '.join(item.title.split()))}"


async def by_day(ctx: AppContext, start: date, count: int) -> dict[date, list[Item]]:
    """The items of each day of [start, start + count) in one query: routines expanded, twins one
    (services/dedupe), all-day first, then by time, high before ordinary before low at one time.
    Matches (sport) included: the caller decides on them; a match is never a twin of his own item, so his line is
    not lost to it."""
    found: dict[date, list[Item]] = {start + timedelta(days=n): [] for n in range(count)}
    for day, item in await active_between(ctx, start, start + timedelta(days=count)):
        found[day].append(item)
    for day, items in found.items():
        own = unique(ctx, [i for i in items if i.topic not in NON_PLAN_TOPICS], one_day=True)
        matches = unique(ctx, [i for i in items if i.topic in NON_PLAN_TOPICS], one_day=True)
        found[day] = sorted(own + matches, key=lambda i: (not i.all_day, hhmm(ctx, i) or "",
                                                         importance.rank(i.meta)))
    return found


async def _lines(ctx: AppContext, day: date, items: list[Item]) -> list[str]:
    lines = [line(ctx, i) for i in items if i.topic not in NON_PLAN_TOPICS]
    for section in ctx.day_sections:
        lines += await section(ctx, day)
    return lines


async def day_lines(ctx: AppContext, day: date) -> list[str]:
    return await _lines(ctx, day, (await by_day(ctx, day, 1))[day])


async def days_text(ctx: AppContext, count: int) -> str:
    today = ctx.clock.today()
    labels = {today: "Сегодня", today + timedelta(days=1): "Завтра"}
    blocks = []
    for day, items in (await by_day(ctx, today, count)).items():
        lines = await _lines(ctx, day, items)
        if not lines and count > DAY:  # the week: only the days with something, then one line if none has
            continue
        head = f"<b>{labels[day]}</b> · {fmt_day(day, today)}" if day in labels else f"<b>{fmt_day(day, today)}</b>"
        blocks.append(f"🗓 {head}\n" + "\n".join(lines or [EMPTY]))
    return _fit(blocks) or f"🗓 <b>Неделя</b>: {EMPTY}"


_MARKS = re.compile(r"^[\u2022\U0001f4cc\s]+")  # the bullet and the pin a line may start with
_TAGS = re.compile(r"<[^>]+>")
_SPAN = re.compile(r"^(\d\d:\d\d)(?:–\d\d:\d\d)?\s+(.*)$")


def _section_deed(line: str) -> dict[str, Any]:
    """A feature's day line (HTML: «<code>10:00–11:30</code> статистика», «📌 лаба 3 · до сб») as a card deed: the
    span's start is the time, the rest the title; a line without a span is an all-day one."""
    text = _MARKS.sub("", " ".join(unescape(_TAGS.sub("", line)).split()))
    span = _SPAN.match(text)
    return {"time": span[1] if span else None, "title": span[2] if span else text, "kind": None}


async def today(ctx: AppContext) -> dict[str, Any]:
    """The «Сегодня» card: today's items as /day lists them, the first timed one
    not before now as `next`, the others in `rest` (timed with the past ones marked, then all-day), so 1 + rest is
    /day's count of today. A feature's lines of the day (ctx.day_sections: a guest's group classes) count as his
    deeds, by time. Undated items are not here, not even counted; `late` is the dated work before today the summary
    post marks ⚠️ (features/board), oldest first, and `overdue` its count."""
    now = ctx.clock.now()
    day = now.date()
    items = [i for i in (await by_day(ctx, day, 1))[day] if i.topic not in NON_PLAN_TOPICS]
    deeds = [{"time": hhmm(ctx, i), "title": " ".join(i.title.split()), "kind": KINDS.get(i.topic or "")}
             for i in items]
    for section in ctx.day_sections:
        deeds += [_section_deed(x) for x in await section(ctx, day)]
    timed = sorted((d for d in deeds if d["time"]), key=lambda d: d["time"])  # stable: his deeds first at a time
    allday = [d for d in deeds if not d["time"]]
    past = sum(1 for d in timed if d["time"] < f"{now:%H:%M}")
    first = timed[past] if past < len(timed) else None
    rest = [{**d, "past": n < past} for n, d in enumerate(timed) if n != past]
    rest += [{**d, "past": False} for d in allday]
    late = [_late(ctx, i, day) for i in await overdue(ctx, day)]
    return {"day": day.isoformat(), "next": first, "rest": rest, "overdue": len(late), "late": late,
            "read_at": now.isoformat(timespec="minutes")}


async def overdue(ctx: AppContext, today: date) -> list[Item]:
    """Dated one-off work left before today, oldest first, one line per deed (twins: services/dedupe): the summary's
    ⚠️ lines and the «Сегодня» card's «просрочено» (an event passes, a class is on its day only)."""
    items = [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE], types=DAY_TYPES, recurring=False)
             if i.start_at is not None and i.type != ItemType.EVENT and not i.meta.get("schedule_key")
             and i.topic not in NON_PLAN_TOPICS and i.topic not in IGNORED_ROLES
             and local_day(ctx, i.start_at) < today]
    return unique(ctx, items)


def _late(ctx: AppContext, item: Item, today: date) -> dict[str, Any]:
    """An overdue deed on the card: its day, time and title, its kind."""
    assert item.start_at is not None
    return {"day": fmt_day(ctx.clock.local(item.start_at), today), "time": hhmm(ctx, item),
            "title": " ".join(item.title.split()), "kind": KINDS.get(item.topic or "")}


def _fit(blocks: list[str]) -> str:
    """The day blocks while they fit one message, cut at a whole line, then MORE."""
    text = "\n\n".join(blocks)
    if len(text) <= MAX_CHARS:
        return text
    kept, size = [], len(MORE) + 1
    for line in text.split("\n"):
        if size + len(line) + 1 > MAX_CHARS:
            break
        kept.append(line)
        size += len(line) + 1
    return "\n".join([*kept, MORE])
