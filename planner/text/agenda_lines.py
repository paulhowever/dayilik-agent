"""The lines of /dd, /day and /pairs: a class with its time in a column, a work with its date mark and countdown.
Neutral ground, so the groupmates' chat, another person's study layer and the model's answers draw them the same."""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING

from planner.models import ItemType
from planner.text import importance
from planner.text.dates import MONTH_SHORT, WEEKDAY_SHORT
from planner.text.links import linked
from planner.text.ru import plural
from planner.text.study import work_url

if TYPE_CHECKING:
    from datetime import date

    from planner.clock import Clock
    from planner.models import Item


def title(item: Item) -> str:
    """The item's name; work from a course site links to its page (the groupmates have the same)."""
    return linked(" ".join(item.title.split()), work_url(item))


def lesson_span(clock: Clock, item: Item) -> str:
    """«10:00–11:30», or «10:00» for a class without an end."""
    assert item.start_at is not None
    start = clock.local(item.start_at)
    return f"{start:%H:%M}–{clock.local(item.end_at):%H:%M}" if item.end_at else f"{start:%H:%M}"


def lesson_line(clock: Clock, item: Item) -> str:
    """«<code>10:00–11:30</code> статистика · ауд. 1234»: the time in a column, the link on the name."""
    span = lesson_span(clock, item)
    name = escape(" ".join(item.title.split()))
    link = str(item.meta.get("link") or "")
    if link.startswith(("https://", "http://")):
        name = f'<a href="{escape(link, quote=True)}">{name}</a>'
    elif link:
        name += f" · {escape(link)}"
    place = f" · {escape(str(item.meta['place']))}" if item.meta.get("place") else ""
    return f"<code>{span}</code> {name}{place}"


def time_note(clock: Clock, item: Item) -> str:
    """«до 20:30» for a timed deadline, «15:00» for a timed class or task, '' for a whole day."""
    if item.start_at is None or item.all_day:
        return ""
    time = f"{clock.local(item.start_at):%H:%M}"
    return f"до {time}" if item.type == ItemType.DEADLINE else time


def soon(today: date, due: date) -> str:
    """The countdown within a week: «🔥 сегодня», «завтра», «через 3 дня»; '' further off."""
    days = (due - today).days
    if days == 0:
        return "🔥 сегодня"
    if days == 1:
        return "завтра"
    return f"через {days} {plural(days, 'день', 'дня', 'дней')}" if 1 < days < 7 else ""


def mark(d: date, today: date) -> str:
    """«вт 20», «вт 10 нояб» in another month, «вт 10 нояб 2027» in another year."""
    text = f"{WEEKDAY_SHORT[d.weekday()]} {d.day:>2}"
    if (d.year, d.month) != (today.year, today.month):
        text += f" {MONTH_SHORT[d.month - 1]}"
    return text + (f" {d.year}" if d.year != today.year else "")


def dated_lines(clock: Clock, rows: list[tuple[date, Item]], countdown: bool = True, marked: bool = False
                ) -> list[str]:
    """«<code>вт 20</code> кр по матану <i>· 15:00 · через 4 дня</i>»: the dates of a block padded to one width;
    the month only when it is not this one. marked: «!» of a high deed, his own lists only (never the chat's)."""
    today = clock.today()
    marks = [mark(d, today) for d, _ in rows]
    width = max(map(len, marks), default=0)
    lines = []
    for text, (due, item) in zip(marks, rows, strict=True):
        notes = [n for n in (time_note(clock, item), soon(today, due) if countdown else "") if n]
        tail = f" <i>· {' · '.join(notes)}</i>" if notes else ""
        flag = importance.mark(item.meta) if marked else ""
        lines.append(f"<code>{text.ljust(width)}</code> {flag}{title(item)}{tail}")
    return lines


def due_line(clock: Clock, item: Item) -> str:
    """Work in a day's block: the day is in its heading, so only the time is said."""
    time = time_note(clock, item)
    return f"📌 {title(item)}" + (f" <i>· {time}</i>" if time else "")
