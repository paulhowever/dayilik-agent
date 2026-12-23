"""A study question read by code: which days, which subject, classes or work.

One parser for the commands' arguments («/pairs стата в чт») and, later, for the narrow fast path of questions in
the groupmates' chat. No model. A word it does not know goes to `rest`: a caller with a non-empty rest and nothing
else gives a hint, never today's answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import TYPE_CHECKING, Literal

from planner.text.dates import parse_date_input, weekday_index
from planner.text.similar import title_key

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

Kind = Literal["pairs", "work"]

_TOKEN_RE = re.compile(r"\d{1,2}:\d{2}|[\w.+\-@]+")  # «10:00» is one word (a time, never the 10th)
_NUMERIC_RE = re.compile(r"\d{1,2}\.\d{1,2}(?:\.\d{2,4})?")
_DAY_OF_MONTH_RE = re.compile(r"(\d{1,2})(-?(?:го|му|е))?")  # «4-го», «к 4-му», «на 4-е»
_PAIRS = frozenset({"пара", "пары", "пар", "паре", "пару", "парах", "парами", "расписание", "расписания",
                    "занятия", "занятие", "занятий"})
_WORK_RE = re.compile(r"(дедлайн|сдава|сдать|сдач|лаб|домашк|задани|курсач|курсов|контрольн|экзам|зач[её]т|отч[её]т"
                      r"|рубеж|тест)\w*|дз|кр|рк")
_THIS = frozenset({"эта", "этой", "эту"})
_NOT_DAYS = ("месяц", "час", "мин", "год", "лет")  # «через N …» that is no number of days
_ON_DAY = frozenset({"на", "к"})  # «на 4», «к 4-му»: a bare number after them is a day of the month
# Words of a question that say nothing about the day, the subject or the kind: never in rest.
FILLER = frozenset({"а", "и", "у", "в", "во", "на", "по", "к", "с", "со", "о", "об", "какие", "какая", "какой",
                    "каких", "когда", "что", "чё", "че", "где", "сколько", "есть", "будет", "будут", "ли", "там",
                    "нас", "нам", "мне", "меня", "скажи", "подскажи", "ну", "вообще", "бот", "@бот", "пожалуйста",
                    "плиз", "вот", "это", "эти", "всё", "все", "еще", "ещё", "уже"})
_CLASS_TYPE_RE = re.compile(r"\([^)]*\)")  # «(лекция)», «(практика)»: the same in every subject, not its name


@dataclass(frozen=True)
class Query:
    days: tuple[date, date] | None  # the first and the last day asked about, both included
    subject: str | None  # the name of the subject it matched, as the snapshot has it
    kind: Kind | None  # classes or work, None when it is neither or both
    rest: str  # the words it did not understand (filler words never are)
    words: frozenset[str] = field(default=frozenset(), compare=False)  # the stems that named the subject

    @property
    def name(self) -> str | None:
        """The subject as people say it: «статистика», not «статистика (практика)»."""
        return " ".join(_CLASS_TYPE_RE.sub(" ", self.subject).split()) if self.subject else None

    @property
    def day(self) -> date | None:
        """The one day asked about, None for a range or none."""
        return self.days[0] if self.days is not None and self.days[0] == self.days[1] else None


def _tokens(text: str) -> list[str]:
    """Words of the question in lower case; a dot ends a word unless it is a date («4.11»)."""
    found = []
    for token in _TOKEN_RE.findall(text.lower()):
        token = token if _NUMERIC_RE.fullmatch(token) else token.strip(".-")
        if token:
            found.append(token)
    return found


def _sunday(day: date) -> date:
    return day + timedelta(days=6 - day.weekday())


def _day_of_month(number: int, today: date) -> date | None:
    """«4-го»: the nearest day with this number, today included («31-го» in November is 31 December)."""
    year, month = today.year, today.month
    for _ in range(3):
        try:
            candidate = date(year, month, number)
        except ValueError:
            candidate = None
        if candidate is not None and candidate >= today:
            return candidate
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return None


def _date_at(tokens: list[str], used: list[bool], i: int, today: date) -> tuple[date, int] | None:
    """A day named by the words from i on: the day and how many words named it."""
    for n in (3, 2, 1):
        if i + n > len(tokens) or any(used[i:i + n]):
            continue
        found = parse_date_input(" ".join(tokens[i:i + n]), today)
        if found is not None:
            return found, n
    m = _DAY_OF_MONTH_RE.fullmatch(tokens[i])
    if m and not used[i]:
        after = tokens[i + 1] if i + 1 < len(tokens) else ""
        before = tokens[i - 1] if i > 0 else ""
        if m[2] or after == "числа" or (before in _ON_DAY and after not in _PAIRS):  # «на 2 пары»: a count
            found = _day_of_month(int(m[1]), today)
            if found is not None:
                return found, 2 if after == "числа" else 1
    return None


def _days(tokens: list[str], used: list[bool], today: date) -> tuple[date, date] | None:
    """The first day or range the words name; its words are marked used."""
    for i, token in enumerate(tokens):
        if used[i]:
            continue
        after = tokens[i + 1] if i + 1 < len(tokens) else ""
        if token in _THIS and after.startswith("недел"):
            used[i] = used[i + 1] = True
            return today, _sunday(today)
        if token.startswith("след"):
            monday = today + timedelta(days=7 - today.weekday())
            if after.startswith("недел"):
                used[i] = used[i + 1] = True
                return monday, monday + timedelta(days=6)
            weekday = weekday_index(after) if after else None
            if weekday is not None:
                used[i] = used[i + 1] = True
                day = monday + timedelta(days=weekday)
                return day, day
        if token == "через" and after.startswith("недел"):  # «через неделю»: one day, as «через 3 дня»
            used[i] = used[i + 1] = True
            return today + timedelta(days=7), today + timedelta(days=7)
        unit = tokens[i + 2] if i + 2 < len(tokens) else ""
        if token == "через" and after.isdigit() and unit.startswith("недел"):  # «через 2 недели»
            used[i] = used[i + 1] = used[i + 2] = True
            day = today + timedelta(weeks=int(after))
            return day, day
        if token == "через" and after.isdigit() and unit.startswith(_NOT_DAYS):
            continue  # «через 2 месяца», «через 3 часа»: no day it can show; the words go to rest
        if token.startswith("недел"):
            used[i] = True
            return today, today + timedelta(days=6)
        if token == "до" and after:
            found = _date_at(tokens, used, i + 1, today)
            if found is not None:
                used[i:i + 1 + found[1]] = [True] * (1 + found[1])
                return today, found[0]
        found = _date_at(tokens, used, i, today)
        if found is not None:
            used[i:i + found[1]] = [True] * found[1]
            return found[0], found[0]
    return None


def subject_key(text: str, glossary: Mapping[str, str]) -> frozenset[str]:
    """The stems of a class or a work name, its abbreviations read out too: «дз вычгем» has «вычи» and «геом»;
    «(лекция)» is no part of a name."""
    text = _CLASS_TYPE_RE.sub(" ", text)
    return title_key(text) | title_key(" ".join(_expand(w, glossary) for w in _tokens(text)))


def matches(query: Query, title: str, glossary: Mapping[str, str] | None = None) -> bool:
    """The item is about the query's subject (always, for a query without one)."""
    return not query.words or query.words <= subject_key(title, glossary or {})


def _expand(token: str, glossary: Mapping[str, str]) -> str:
    """«вычгему» → «вычислительная геометрия»: the glossary's word, a short ending off."""
    for word in (token, token[:-1], token[:-2]):
        if len(word) >= 2 and word in glossary:
            return glossary[word]
    return token


def parse_study_query(text: str, today: date, subjects: Iterable[str],
                      glossary: Mapping[str, str] | None = None) -> Query:
    """subjects: the names of the classes and the work the caller can show (the study layer); a word is a subject
    only when it names one of them, so a glossary entry of the owner's (a doctor, a friend) never is one.
    glossary: the abbreviations of the base the question is asked in (the owner's seed is in his base)."""
    words = glossary or {}
    tokens = _tokens(text)
    used = [False] * len(tokens)
    days = _days(tokens, used, today)
    kinds: set[Kind] = set()
    for i, token in enumerate(tokens):
        if used[i]:
            continue
        if token in _PAIRS:
            kinds.add("pairs")
            used[i] = True
        elif _WORK_RE.fullmatch(token):
            kinds.add("work")
            used[i] = True
    keys = [(s, subject_key(s, words)) for s in subjects]
    asked: frozenset[str] = frozenset()
    first: str | None = None
    for i, token in enumerate(tokens):
        if used[i] or token in FILLER or (len(token) < 3 and token not in words):  # «яз»: his glossary's only
            continue
        key = title_key(_expand(token, words))
        match = next((s for s, k in keys if key and key <= k), None)
        if match is not None:
            used[i] = True
            asked |= key
            first = first or match
    subject = next((s for s, k in keys if asked and asked <= k), first)
    rest = " ".join(t for t, u in zip(tokens, used, strict=True) if not u and t not in FILLER)
    kind = next(iter(kinds)) if len(kinds) == 1 else None
    return Query(days, subject, kind, rest, asked if subject else frozenset())
