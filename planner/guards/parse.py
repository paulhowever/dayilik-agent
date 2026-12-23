"""The guards of the parse: the model's items against the line they were read from.

to_drafts applies the day's guards in this order: header_day, writing_day, last_year, unnamed_today, week_is_no_day.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import date, time

from planner.guards.registry import corrects, refuses
from planner.models import ItemType
from planner.text import deadlines
from planner.text.dates import has_explicit_date, roll_forward_if_past
from planner.text.deeds import (
    _ASK_TASK_RE, _DD_RE, _PART_OF_DAY_RE, _WEEK_RE, _names_time, _not_a_deed, has_infinitive, names_day,
    user_words_title,
)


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
    if day is None or (sent - day).days <= 7 or has_explicit_date(line):
        return day
    near = (roll_forward_if_past(day, sent, line) - sent).days <= 14
    return day if near and names_day(line) else None


@corrects
def last_year(day: date | None, sent: date, line: str) -> date | None:
    return None if day is None else roll_forward_if_past(day, sent, line)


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
    kept = notes and kind == ItemType.NOTE and not dated
    if _ASK_TASK_RE.search(line):
        return ItemType.TASK
    if kind == ItemType.NOTE and not kept:  # a plan topic holds deeds
        kind = ItemType.EVENT if timed and not has_infinitive(title) else ItemType.TASK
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
