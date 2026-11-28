"""«каждую сб купить воду», «по пн и чт разобрать почту», «раз в 2 недели сменить фильтр» -> a recurrence rule.

Done in code, not by the model: the rule must be exact and the strict JSON schema of the parser stays small.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from dateutil.rrule import rrulestr

from planner.text.dates import WEEKDAY_SHORT

BYDAY = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
SHORT_DAYS = WEEKDAY_SHORT
_NO_CYR = r"(?<![а-яё])"
_END = r"(?![а-яё])"
_DAY = (
    rf"{_NO_CYR}(?:понедельник\w*|вторник\w*|сред\w*|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*"
    rf"|пн|вт|ср|чт|пт|сб|вс){_END}"
)
_DAY_STEMS = (("понедельник", 0), ("вторник", 1), ("сред", 2), ("четверг", 3), ("пятниц", 4), ("суббот", 5),
              ("воскресень", 6), ("пн", 0), ("вт", 1), ("ср", 2), ("чт", 3), ("пт", 4), ("сб", 5), ("вс", 6))
_DAY_LIST = re.compile(
    rf"{_NO_CYR}(?:кажд\w+|по){_END}\s+((?:{_DAY})(?:\s*(?:,|/|и по|и)\s*(?:{_DAY}))*)", re.IGNORECASE)
_WORDS = ("один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять", "десять", "одиннадцать",
          "двенадцать")
_NUMBERS = {"одну": 1, "две": 2, **{word: n for n, word in enumerate(_WORDS, 1)}}
_N = rf"(\d{{1,3}}|{'|'.join(_NUMBERS)})"
_EVERY_N_WEEKS = re.compile(rf"{_NO_CYR}(?:раз в|кажд\w+)\s+{_N}?\s*недел\w*{_END}", re.IGNORECASE)
_EVERY_N_DAYS = re.compile(rf"{_NO_CYR}(?:раз в|кажд\w+)\s+{_N}\s+(?:день|дня|дней){_END}", re.IGNORECASE)
# «в сб», «по вторникам и пт» — only the exact forms of a day: «в среднем» is no Wednesday
_DAY_FORM = (
    r"(?:понедельник(?:ам|и)?|вторник(?:ам|и)?|сред(?:ам|у|а|ы)|четверг(?:ам|и)?|пятниц(?:ам|у|а|ы)|"
    rf"суббот(?:ам|у|а|ы)|воскресень(?:ям|е|я)|пн|вт|ср|чт|пт|сб|вс){_END}"
)
_ON_DAYS = re.compile(
    rf"{_NO_CYR}(?:во|в|по)\s+({_DAY_FORM}(?:\s*(?:,|/|и по|и)\s*{_DAY_FORM})*)", re.IGNORECASE)
_DAILY = re.compile(rf"{_NO_CYR}(?:каждый день|ежедневно|кажд\w+ (?:утро|вечер)){_END}", re.IGNORECASE)
_MONTHLY = re.compile(rf"{_NO_CYR}(?:раз в месяц|ежемесячно|каждый месяц){_END}", re.IGNORECASE)
_WEEKDAYS = re.compile(rf"{_NO_CYR}(?:по будням|каждый будний день){_END}", re.IGNORECASE)
_WEEKENDS = re.compile(rf"{_NO_CYR}(?:по выходным|каждые выходные){_END}", re.IGNORECASE)
_WEEKLY = re.compile(rf"{_NO_CYR}(?:еженедельно|каждую неделю){_END}", re.IGNORECASE)


MAX_DAYS, MAX_WEEKS = 365, 52  # a year: a longer interval is a slip, not a routine
NOTE_DEED_WORDS = 4  # in a notes topic: the words a line may hold besides its «раз в N …»


@dataclass(frozen=True)
class Repeat:
    freq: str  # DAILY | WEEKLY | MONTHLY
    days: tuple[int, ...] = ()  # weekdays, 0 = Monday (WEEKLY only)
    interval: int = 1

    def first_on_or_after(self, start: date) -> date:
        if self.freq != "WEEKLY" or not self.days:
            return start
        for offset in range(7):
            if (start + timedelta(days=offset)).weekday() in self.days:
                return start + timedelta(days=offset)
        return start

    def skips_today(self, day: date) -> date:
        """The first time of a rule that names no day and was made on `day`: the next one, so the evening never asks
        about it the day it is written. A daily one is for today too."""
        if self.days or (self.freq == "DAILY" and self.interval == 1):
            return self.first_on_or_after(day)
        start = datetime.combine(day, time())
        following = rrulestr(self.rrule(day), dtstart=start).after(start)
        return following.date() if following else day

    def rrule(self, first: date) -> str:
        parts = [f"FREQ={self.freq}"]
        if self.freq == "WEEKLY":
            days = self.days or (first.weekday(),)
            parts.append("BYDAY=" + ",".join(BYDAY[d] for d in sorted(days)))
        elif self.freq == "MONTHLY":
            parts.append(f"BYMONTHDAY={first.day}")
        if self.interval > 1:
            parts.append(f"INTERVAL={self.interval}")
        return ";".join(parts)


def _weekday_of(token: str) -> int | None:
    token = token.lower().replace("ё", "е")
    for stem, number in _DAY_STEMS:
        if token == stem or (len(stem) > 2 and token.startswith(stem)):
            return number
    return None


def _days_in(text: str) -> tuple[int, ...]:
    found = {_weekday_of(m.group(0)) for m in re.finditer(_DAY, text, re.IGNORECASE)}
    return tuple(sorted(d for d in found if d is not None))


def _number(token: str | None) -> int:
    token = (token or "1").lower()
    return int(token) if token.isdigit() else _NUMBERS[token]


def parse_repeat(text: str) -> Repeat | None:
    """The recurrence a line asks for, or None for an ordinary one-off line."""
    if _MONTHLY.search(text):
        return Repeat("MONTHLY")
    if _DAILY.search(text):
        return Repeat("DAILY")
    if _WEEKDAYS.search(text):
        return Repeat("WEEKLY", (0, 1, 2, 3, 4))
    if _WEEKENDS.search(text):
        return Repeat("WEEKLY", (5, 6))
    if in_days := _EVERY_N_DAYS.search(text):
        interval = _number(in_days.group(1))
        return Repeat("DAILY", interval=interval) if 0 < interval <= MAX_DAYS else None
    every = _EVERY_N_WEEKS.search(text)
    listed = _DAY_LIST.search(text)
    days = _days_in(listed.group(1)) if listed else ()
    if every:
        interval = _number(every.group(1))
        return Repeat("WEEKLY", days or _days_in(text), interval) if 0 < interval <= MAX_WEEKS else None
    if listed and days:
        return Repeat("WEEKLY", days)
    if _WEEKLY.search(text):
        return Repeat("WEEKLY", _days_in(text))
    return None


def is_interval_deed(text: str) -> bool:
    """Whether a line of a notes topic with no date is a routine and not a musing: one line, an interval said with a
    number («раз в 2 недели», not «по выходным» or «каждый день»), at most NOTE_DEED_WORDS words besides it, no
    second sentence."""
    line = text.strip().rstrip(".!")
    phrase = _EVERY_N_DAYS.search(line) or _EVERY_N_WEEKS.search(line)
    if phrase is None or phrase.group(1) is None or parse_repeat(line) is None:
        return False
    before, after = line[:phrase.start()], line[phrase.end():]
    if "\n" in line or re.search(r"[.!?…;]", before + after) or re.search(r":|\s[—–-]\s", after):
        return False
    return len(re.findall(r"\w+", f"{before} {after}")) <= NOTE_DEED_WORDS


_PHRASES = (_MONTHLY, _DAILY, _WEEKDAYS, _WEEKENDS, _EVERY_N_DAYS, _EVERY_N_WEEKS, _DAY_LIST, _WEEKLY)


def strip_repeat(title: str, rep: Repeat | None = None) -> str:
    """'каждую сб купить воду' -> 'купить воду': the rule lives in meta.rrule, the title keeps the action.
    rep: the rule of the whole line; «в сб» leaves the title when the rule took its day from those words."""
    cleaned = title
    rep = rep or parse_repeat(title)
    if rep and rep.freq == "WEEKLY" and rep.days and not _DAY_LIST.search(title):
        cleaned = _ON_DAYS.sub(
            lambda m: " " if set(_days_in(m.group(1))) <= set(rep.days) else m.group(0), cleaned)
    for pattern in _PHRASES:
        cleaned = pattern.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,;:-–—")
    return cleaned or title


def describe(rrule: str) -> str:
    """'FREQ=WEEKLY;BYDAY=MO,TH' -> 'пн, чт'; 'FREQ=DAILY' -> 'каждый день'."""
    parts = dict(p.split("=", 1) for p in rrule.split(";") if "=" in p)
    interval = int(parts.get("INTERVAL") or 1)
    freq = parts.get("FREQ", "")
    if freq == "DAILY":
        return "каждый день" if interval == 1 else f"раз в {interval} дн."
    if freq == "MONTHLY":
        return f"каждый месяц, {parts['BYMONTHDAY']}-го" if parts.get("BYMONTHDAY") else "каждый месяц"
    if freq == "WEEKLY":
        days = [d for d in parts.get("BYDAY", "").split(",") if d in BYDAY]
        names = ", ".join(SHORT_DAYS[BYDAY.index(d)] for d in days)
        if days == ["MO", "TU", "WE", "TH", "FR"]:
            names = "по будням"
        elif days == ["SA", "SU"]:
            names = "по выходным"
        if interval > 1:
            return f"раз в {interval} нед." + (f": {names}" if names else "")
        return names or "каждую неделю"
    return rrule
