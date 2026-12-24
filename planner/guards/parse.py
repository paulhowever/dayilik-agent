"""The guards of the parse: the model's items against the line they were read from.

to_drafts applies the day's guards in this order: header_day, writing_day, last_year, unnamed_today, week_is_no_day.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from datetime import date, time

from planner.guards.registry import corrects, refuses
from planner.models import ItemType
from planner.text import deadlines
from planner.text.dates import has_explicit_date, parse_date_input, roll_forward_if_past, weekday_index
from planner.text.deeds import (
    _ASK_TASK_RE, _DD_RE, _PART_OF_DAY_RE, _WEEK_RE, _names_time, _not_a_deed, by_an_hour, has_infinitive,
    is_meeting, names_day, of_the_past, user_words_title,
)

_NAMED = ("сегодня", "завтра", "послезавтра")


@corrects
def title_in_his_words(title: str, line: str, *, first: bool = True) -> str:
    """The title uses only his words, else it is his line.

    Saves: «отчёт сдать» turned into «защита отчёта»."""
    return user_words_title(title, line, first=first)


@corrects
def header_day(day: date | None, plan: date | None, line: str) -> date | None:
    """Under a day header of the weekly plan the day is the header's, computed by code. plan: that day.

    Saves: a line under «чт» that the model put on Friday."""
    return plan if plan is not None and (day is None or not has_explicit_date(line)) else day


@corrects
def writing_day(day: date | None, sent: date, line: str) -> date | None:
    """A day long past that the line does not say is the day an edited message was written, not the deed's.
    A named day («в пятницу») that falls in the coming two weeks but for its year is left to last_year; one of the
    past («в прошлую пятницу», «сдал в пятницу») is not: no day rather than a future one.

    Saves: an undated line of a plan edited two weeks later, put on the day the plan was written."""
    if day is None or (sent - day).days <= 7 or has_explicit_date(line):
        return day
    near = (roll_forward_if_past(day, sent, line) - sent).days <= 14
    return day if near and names_day(line) and not of_the_past(line) else None


@corrects
def last_year(day: date | None, sent: date, line: str) -> date | None:
    """A date long past with no year said is its next occurrence. A day he named by a word («в пятницу») is held
    against that word: last year's Friday is no Friday now.

    Saves: «кр 5 янв» written in October and put on last January."""
    if day is None:
        return None
    ahead = roll_forward_if_past(day, sent, line)
    return ahead if ahead == day or has_explicit_date(line) else _day_of_his_words(ahead, sent, line)


def _day_of_his_words(ahead: date, sent: date, line: str) -> date | None:
    """ahead, when it agrees with the day word of the line; else the day of that word. Of two days in one line («к
    понедельнику прочитать, обсудим в среду») the deed's own is not known, so there is none."""
    low = line.lower().replace("ё", "е")
    words = [w for w in re.findall(r"[а-я]+", low) if w in _NAMED or weekday_index(w) is not None]
    if not words:  # «щас» is today; a line with no day word at all is writing_day's
        return ahead if ahead == sent or not names_day(line) else None
    days = {parse_date_input(w, sent, ahead=True) for w in words}
    if len(days) > 1:
        return None
    if ahead in days or weekday_index(words[0]) == ahead.weekday():
        return ahead
    return days.pop() if not re.search(r"\bследующ|\bчерез\b", low) else None


@corrects
def sending_time(start: time | None, sent: time, line: str) -> time | None:
    """The minute the message was sent is not the deed's time unless the line says it.

    Saves: «завтра купить хлеб», sent at 11:00, put on tomorrow 11:00."""
    return None if start is not None and start == sent and not _names_time(line, start) else start


@corrects
def unnamed_today(day: date | None, sent: date, start: time | None, line: str) -> date | None:
    """Today is the deed's day only when the line names it, by a day, a part of the day or a time.

    Saves: «почитать теорию» put on the day it was written."""
    named = day != sent or start is not None or names_day(line) or _PART_OF_DAY_RE.search(line)
    return day if named else None


@corrects
def week_is_no_day(day: date | None, start: time | None, line: str) -> date | None:
    """«на этой неделе» is a week: no day of it is the deed's.

    Saves: «на этой неделе прочитать статью» put on the Friday the model picked."""
    return None if start is None and _WEEK_RE.search(line) and not names_day(line) else day


@corrects
def type_he_said(kind: ItemType, line: str, title: str, *, dated: bool, timed: bool = False,
                 notes: bool = False) -> ItemType:
    """The type he said in the line wins over the model's: «поставь таску» is a task, «дд 18.11» a deadline.
    A note in a plan topic is a deed: a meeting when it has an hour and is one («созвон в 12:00»), a deadline when the
    hour is its term («дз к 18:00»), else a task; ideas live in it, work and me. notes: another person's chat, which
    has no such topics (NOTE_ROLES): there an undated note is one by its meaning («идея: …»), one with a day a deed.

    Saves: «дд по курсачу 18.11» kept as an event with no reminder of a deadline."""
    kept = notes and kind == ItemType.NOTE and not dated
    if _ASK_TASK_RE.search(line):
        return ItemType.TASK
    if kind == ItemType.NOTE and not kept:  # a plan topic holds deeds
        kind = ItemType.TASK
        if timed and not has_infinitive(title):
            kind = ItemType.EVENT if is_meeting(title) else ItemType.DEADLINE if by_an_hour(line) else kind
    if _DD_RE.search(line) and dated and kind in (ItemType.TASK, ItemType.EVENT):
        return ItemType.DEADLINE
    if kind == ItemType.DEADLINE and deadlines.is_a_test_day(title, line) and not _DD_RE.search(line):
        return ItemType.EVENT  # a test is written on its day
    return kind


@corrects
def raw_deadline(title: str, line: str) -> str:
    """A card's «Soft deadline 8 нояб.» copied into a study title is the task, then which deadline.

    Saves: a title that repeats the raw line of the course page."""
    name = deadlines.task_title(title) if deadlines.raw_line(title) else ""
    return deadlines.his_format(name, deadlines.deadline_kind(line))[:200] if name else title


@refuses
def item_twice(key: tuple[object, ...], seen: Collection[tuple[object, ...]]) -> bool:
    """One deed the model gave twice from one line, maybe with two types, is one item.

    Saves: «пр (+ сдать дз)» as an event and a deadline of the same title and day."""
    return key in seen


@refuses
def piece_of_a_deed(title: str, line: str, others: bool) -> bool:
    """A piece cut from a line whose deed is another item is no item. others: the line has more than one.

    Saves: «закинь таску, почитать теорию + матан» as three cards."""
    return _not_a_deed(title, line, others)


@refuses
def lost_line(line: int, covered: Collection[int]) -> bool:
    """A line the model neither read nor skipped still gets a plain card. covered: the lines it answered for.

    Saves: the third deed of a list, gone without a word."""
    return line not in covered
