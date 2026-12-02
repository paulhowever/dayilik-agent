
from __future__ import annotations

from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.models import ItemType
from planner.services.agenda import active_between, hhmm
from planner.services.dedupe import unique
from planner.text import importance
from planner.text.dates import fmt_day
from planner.topics import NON_PLAN_TOPICS

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import Item

EMPTY = "пусто"
DAY = 2  # /day: today and tomorrow
WEEK = 7  # /week: seven days from today
MAX_CHARS = 3900  # one Telegram message is 4096 characters; a busy week is cut at whole lines below that
MORE = "…и ещё дела — не влезли в одно сообщение"


def line(ctx: AppContext, item: Item, title: str | None = None) -> str:
    """«• 15:00 ⏳ ! отчёт»: the time, the deadline's mark, «!» of a high deed, the title (HTML of the caller, the
    escaped title by default)."""
    t = hhmm(ctx, item)
    mark = ("⏳ " if item.type == ItemType.DEADLINE else "") + importance.mark(item.meta)
    return f"• {t + ' ' if t else ''}{mark}{title or escape(' '.join(item.title.split()))}"


async def by_day(ctx: AppContext, start: date, count: int) -> dict[date, list[Item]]:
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
