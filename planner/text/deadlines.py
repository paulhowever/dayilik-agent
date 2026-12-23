"""A study task as he writes it: «<задание>, мягкий дд» / «…, хард дд» — the subject lives in the item's field
and the date in its term, so a card's raw «Soft deadline 8 нояб. 2026 г.,» never stays in a title."""

from __future__ import annotations

import re
from collections.abc import Iterable

from planner.text.deeds import _URL_RE

# A card's own deadline line («Soft deadline 8 нояб. 2026 г., 23:59 GMT+3»): to the end of its clause
# (a date or a time follows the word: «deadline scheduling» in a title is no card's line)
_RAW_RE = re.compile(r"[;,.\s]*\b(?:(?:soft|hard)\s+)?deadline\s*:?\s*\d[^;]*", re.IGNORECASE)
_SAID_RE = re.compile(r"[;,\s]*(?<![\wё])(?:(?:мягк|ж[её]стк)\w*\s+(?:дд|дедлайн\w*)|хард(?:\s+(?:дд|дедлайн\w*))?)"
                      r"(?![\wё])", re.IGNORECASE)
_SOFT_RE = re.compile(r"\bsoft\s+deadline\b|(?<![\wё])мягк\w*\s+(?:дд|дедлайн)", re.IGNORECASE)
_HARD_RE = re.compile(r"\bhard\s+deadline\b|(?<![\wё])(?:ж[её]стк\w*\s+(?:дд|дедлайн)|хард(?![\wё]))", re.IGNORECASE)
# Words that name no task: «новый дд по матану» is news of a deadline, not its name
_FILLER = {"новый", "новое", "новая", "дд", "дедлайн", "срок", "по", "дз", "задание", "задача", "на", "к", "и"}


def deadline_kind(text: str) -> str | None:
    """«мягкий» or «хард» when the text says which deadline it is, else None."""
    if _SOFT_RE.search(text):
        return "мягкий"
    return "хард" if _HARD_RE.search(text) else None


def task_title(title: str) -> str:
    """The title without a card's deadline line, the soft/hard word and links ('' when nothing else is left)."""
    name = _URL_RE.sub(" ", _SAID_RE.sub("", _RAW_RE.sub("", title)))
    return " ".join(name.split()).strip(" ,;:.-–—")


def names_task(name: str, said: Iterable[str] = ()) -> bool:
    """Something in the name beyond «новый дд по <предмет>»."""
    skip = _FILLER | {w.lower() for w in said}
    return any(w not in skip for w in re.findall(r"[\wё]+", name.lower()))


def his_format(name: str, kind: str | None) -> str:
    return f"{name}, {kind} дд" if kind else name


def first_url(text: str) -> str | None:
    m = _URL_RE.search(text)
    return m[0] if m else None


def raw_line(title: str) -> bool:
    """A card's deadline line copied into a title («…; Soft deadline 8 нояб.»)."""
    return bool(_RAW_RE.search(title))


_TEST_RE = re.compile(r"(?<![а-яёa-z])кр(?![а-яёa-z])|контрольн|экзамен|зач[её]т|коллоквиум|летучк", re.IGNORECASE)
_HAND_IN_RE = re.compile(
    r"(?<![а-яё])(?:сдать|сдача|сдаём|подготов\w*|подгот|принести|пересда\w*|до|к)(?![а-яё])", re.IGNORECASE)


def names_test(text: str) -> bool:
    """Контрольная, экзамен, зачёт, коллоквиум, летучка: a thing written on a day, nothing to hand in."""
    return bool(_TEST_RE.search(text))


_DEADLINE_WORD_RE = re.compile(r"soft|hard|deadline|(?<![а-яё])(?:хард|мягк|ж[её]стк)", re.IGNORECASE)


def is_a_test_day(title: str, said: str = "") -> bool:
    """The title is the test itself, not «сдать кр до пт», «подготовить билеты к экзамену до 15.12» or a study
    task with its own «Soft/Hard deadline» / «хард» (said: the line as he wrote it)."""
    return names_test(title) and not _HAND_IN_RE.search(title) and not _DEADLINE_WORD_RE.search(f"{title} {said}")
