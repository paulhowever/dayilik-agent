
from __future__ import annotations

from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.models import ItemType
from planner.services.agenda import active_between, hhmm
from planner.services.dedupe import unique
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


def _line(ctx: AppContext, item: Item) -> str:
    t = hhmm(ctx, item)
    mark = "⏳ " if item.type == ItemType.DEADLINE else ""
    return f"• {t + ' ' if t else ''}{mark}{escape(' '.join(item.title.split()))}"


async def day_lines(ctx: AppContext, day: date) -> list[str]:
    found = [i for _, i in await active_between(ctx, day, day + timedelta(days=1)) if i.topic not in NON_PLAN_TOPICS]
    items = unique(ctx, found, one_day=True)
    items.sort(key=lambda i: (not i.all_day, hhmm(ctx, i) or ""))
    lines = [_line(ctx, i) for i in items]
    for section in ctx.day_sections:
        lines += await section(ctx, day)
    return lines


async def days_text(ctx: AppContext, count: int) -> str:
    today = ctx.clock.today()
    labels = {today: "Сегодня", today + timedelta(days=1): "Завтра"}
    blocks = []
    for n in range(count):
        day = today + timedelta(days=n)
        lines = await day_lines(ctx, day)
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
