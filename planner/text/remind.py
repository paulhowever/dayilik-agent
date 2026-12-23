"""«напомни в 18 полить цветы», «напомни завтра в 9:30 …», «напомни через 2 часа …»: the time of a reminder read
by code, for when the model cannot (a guest's limit or the provider down, services/reminders).

Only what is said outright counts: a clock time («в 18», «в 9:30», «в 7 вечера») or a span («через 2 часа»), alone
or with a day (сегодня, завтра, послезавтра, a weekday, a date). A day without a clock time, a question and anything
else is not read: None, and the caller keeps the message as is. The hour is read as the model's prompt reads it
(«в 18» is 18:00); «в 7 вечера» and the like move it to the afternoon.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from planner.text.dates import month_index, nearest_future, weekday_index

MAX_AHEAD = timedelta(days=366)
WHAT_CHARS = 300

_SEP = r"[\s,:;—–-]*"
_PREFIX = re.compile(rf"^\s*(?:напомни(?:ть)?|поставь напоминание|напоминание)(?![а-яё]){_SEP}"
                     rf"(?:мне(?![а-яё]){_SEP})?", re.IGNORECASE)
# a number with a unit next to an hour is an amount, not a clock time: «в 3 местах», «в 2 раза»
_AMOUNT = (r"(?!\s*(?:раз\w*|мест\w*|штук\w*|минут\w*|мин\b|секунд\w*|дн\w*|недел\w*|месяц\w*|год\w*|лет\b|"
           r"[-–](?:х|ти)\b|%|кг|руб\w*|₽|тыс\w*))")
_CLOCK = re.compile(r"(?<![\w:.,])(?:(?:в|к|на)\s+)?(\d{1,2}):(\d{2})(?![\d:])", re.IGNORECASE)
_HOUR = re.compile(r"(?<![\w:.,])в\s+(\d{1,2})(?!\d)(?:[.\s](\d{2})(?![\d:]))?"
                   r"(?:\s*(?:часов|часа|час|ч)(?![а-яё]))?(?:\s*(утра|дня|вечера|ночи)(?![а-яё]))?"
                   rf"(?![\d:.,]\d){_AMOUNT}", re.IGNORECASE)
_SPAN = re.compile(r"(?<![а-яё])через\s+(?:(\d{1,3}|пару)\s*(мин\w*|ч(?:ас\w*)?|д(?:н\w*|ень|ня)|нед\w*)|"
                   r"(полчаса|час|минуту|день|неделю))(?![а-яё])", re.IGNORECASE)
_DAY_WORD = re.compile(r"(?<![а-яё])(?:(?:на|в)\s+)?(сегодня|завтра|послезавтра)(?![а-яё])", re.IGNORECASE)
_WEEKDAY = re.compile(r"(?<![а-яё])(?:в|во|на)\s+(понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье|"
                      r"пн|вт|ср|чт|пт|сб|вс)(?![а-яё])", re.IGNORECASE)
_NUM_DATE = re.compile(r"(?<![\w:.,])(?:(?:на|в|к)\s+)?(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?(?![\d:.,]\d|[\d:])",
                       re.IGNORECASE)
_WORD_DATE = re.compile(
    r"(?<![\w:.,])(?:(?:на|в|к)\s+)?(\d{1,2})\s+(январ[яь]|янв|феврал[яь]|фев|марта|мар|апрел[яь]|апр|ма[яй]|"
    r"июн[яь]|июн|июл[яь]|июл|августа|авг|сентябр[яь]|сент?|октябр[яь]|окт|ноябр[яь]|нояб?|декабр[яь]|дек)\.?"
    r"(?![а-яё])", re.IGNORECASE)
_LEAD = re.compile(r"^(?:что|чтобы)(?![а-яё])\s*", re.IGNORECASE)
_SPANS = {"мин": "minutes", "ч": "hours", "д": "days", "нед": "weeks"}
_FIXED = {"полчаса": timedelta(minutes=30), "час": timedelta(hours=1), "минуту": timedelta(minutes=1),
          "день": timedelta(days=1), "неделю": timedelta(weeks=1)}


@dataclass(frozen=True)
class Reminder:
    due: datetime
    what: str


def _clock(body: str) -> tuple[tuple[int, int], time] | None:
    """The first clock time that is one: its span in the body and the time."""
    for m in _CLOCK.finditer(body):
        h, mi = int(m[1]), int(m[2])
        if h < 24 and mi < 60:
            return m.span(), time(h, mi)
    for m in _HOUR.finditer(body):
        h, mi, part = int(m[1]), int(m[2] or 0), (m[3] or "").lower()
        if part == "вечера" and 1 <= h <= 11:
            h += 12
        elif part == "дня" and 1 <= h <= 6:
            h += 12
        elif part == "ночи":
            h = 0 if h == 12 else h + 12 if 6 <= h <= 11 else h
        if h < 24 and mi < 60:
            return m.span(), time(h, mi)
    return None


def _day(body: str, today: date) -> tuple[tuple[int, int], date, bool] | None:
    """The day the body names: its span, the date and whether it is a weekday (which rolls a week on when passed)."""
    if m := _DAY_WORD.search(body):
        return m.span(), today + timedelta(days=("сегодня", "завтра", "послезавтра").index(m[1].lower())), False
    if m := _WEEKDAY.search(body):
        wd = weekday_index(m[1])
        if wd is not None:
            return m.span(), today + timedelta(days=(wd - today.weekday()) % 7), True
    for m in _NUM_DATE.finditer(body):
        day, month = int(m[1]), int(m[2])
        if not 1 <= month <= 12:
            continue
        found = _date(day, month, m[3], today)
        if found is not None:
            return m.span(), found, False
    for m in _WORD_DATE.finditer(body):
        month = month_index(m[2])
        found = _date(int(m[1]), month, None, today) if month else None
        if found is not None:
            return m.span(), found, False
    return None


def _date(day: int, month: int, year: str | None, today: date) -> date | None:
    if year is None:
        return nearest_future(month, day, today)
    try:
        return date(int(year), month, day)
    except ValueError:
        return None


def _what(body: str, spans: list[tuple[int, int]]) -> str:
    for start, end in sorted(spans, reverse=True):
        body = f"{body[:start]} {body[end:]}"
    text = _LEAD.sub("", " ".join(body.split()).strip(" ,.;:-—–"))
    return text.strip(" ,.;:-—–")[:WHAT_CHARS]


def _span(m: re.Match[str]) -> tuple[timedelta, bool]:
    """A span as «через 2 часа»: how long, and whether it counts in days (then a clock time may go with it)."""
    if m[3]:
        delta = _FIXED[m[3].lower()]
    else:
        n = 2 if m[1].lower() == "пару" else int(m[1])
        unit = m[2].lower()
        key = "нед" if unit.startswith("нед") else unit[0] if unit[0] in "чд" else unit[:3]
        delta = timedelta(**{_SPANS[key]: n})
    return delta, delta >= timedelta(days=1)


def read(text: str, now: datetime) -> Reminder | None:
    """The reminder the text asks for if its time is said outright, else None. now: aware, in the person's zone."""
    prefix = _PREFIX.match(text or "")
    body = (text or "")[prefix.end():] if prefix else (text or "").strip()
    if "?" in body:  # «напомни, что у меня завтра?» asks, it does not set
        return None
    today, spans = now.date(), []
    span = _SPAN.search(body)
    clock = _clock(body)
    if span:
        delta, by_days = _span(span)
        spans.append(span.span())
        if by_days and clock is not None:  # «через 3 дня в 10»
            spans.append(clock[0])
            due = datetime.combine(today + delta, clock[1], tzinfo=now.tzinfo)
        else:
            due = (now + delta).replace(second=0, microsecond=0)
    elif clock is not None:
        spans.append(clock[0])
        masked = body[:clock[0][0]] + " " * (clock[0][1] - clock[0][0]) + body[clock[0][1]:]
        named = _day(masked, today)
        day = named[1] if named else today
        due = datetime.combine(day, clock[1], tzinfo=now.tzinfo)
        if named:
            spans.append(named[0])
        late = due < now - timedelta(minutes=1)
        if late and (named is None or named[2]):  # «в 9» at noon is tomorrow's; «в пятницу» on a Friday, the next
            due += timedelta(days=1 if named is None else 7)
        elif late:
            return None
    else:
        return None
    what = _what(body, spans)
    if not what or not now - timedelta(minutes=1) <= due <= now + MAX_AHEAD:
        return None
    return Reminder(due, what)
