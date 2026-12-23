"""The level of a deed by his word: «важно», «срочно», «обязательно», `!` first or
`!!` last make it high; «не горит», «не срочно», «неважно», «если успею» low; no word — ordinary (no key in meta).
A single `!` at the end is a feeling, not a level («купить молоко!»). An exam, a test, a defence, a кр, an interview
are high by their kind. Pure helpers: services and features import them."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from typing import Literal

Level = Literal["high", "low"]
HIGH: Level = "high"
LOW: Level = "low"
KEY = "importance"  # Item.meta[KEY]; an ordinary deed has no key

_NOT_RU = r"(?<![а-яё])"
_END_RU = r"(?![а-яё-])"
# The word counts only where he puts a mark on the line: at its start («важно: отчёт», «важно не забыть паспорт») or
# at its end after a comma or a colon («отчёт до пт, срочно»). Inside a sentence («узнать, что важно для собеса»),
# a quote or a link it is his speech: neither the level nor the title changes.
_HIGH_WORDS = r"(?:важно|срочно|обязательно|критично|приоритет)"
_LOW_WORDS = (r"(?:не\s+горит|не\s+срочно|не\s*важно(?:,?\s+когда)?|не\s+обязательно|если\s+успею|когда-нибудь|"
              r"по\s+возможности|низкий\s+приоритет)")
_MARKS = r"(?:❗️?|‼️?|🔥)"


def _start(words: str) -> re.Pattern[str]:
    return re.compile(r"^\s*" + words + _END_RU + r"(?!\s+ли" + _END_RU + r")\s*[:,—–-]?\s*", re.I)


def _end(words: str) -> re.Pattern[str]:
    return re.compile(r"\s*[,:;—–]\s*(?:это\s+)?" + words + _END_RU + r"[\s!.]*$", re.I)


_LOW_START, _LOW_END = _start(_LOW_WORDS), _end(_LOW_WORDS)
_HIGH_START, _HIGH_END = _start(_HIGH_WORDS), _end(_HIGH_WORDS)
_LEAD_RE = re.compile(r"^\s*(?:!+|" + _MARKS + r")\s*")
_TAIL_RE = re.compile(r"\s*(?:!{2,}|" + _MARKS + r")\s*$")
_URL_END_RE = re.compile(r"\S*(?:https?://|www\.|t\.me/)\S*$", re.I)
# His own exam, test, interview or defence, named first (after «завтра», «сдать», «написать»): not a subject
# («лаба по защите информации»), not someone else's («подарок другу к защите», «помочь другу с кр»).
# A kind's group name → its word in the setting important_kinds (all five by default)
KINDS = {"exam": "экзамен", "credit": "зачёт", "defence": "защита", "test": "кр", "interview": "собес"}
_KIND_RE = re.compile(
    r"^\s*(?:(?:сегодня|завтра|послезавтра|сдать|сдавать|написать|писать|пройти|в\s+(?:пн|вт|ср|чт|пт|сб|вс))\s+)*"
    r"(?:(?P<exam>экзамен(?:а|у|ом|е|ы|ов)?)|(?P<credit>зач[её]т(?:а|у|ом|е|ы|ов)?)|(?P<test>кр)|"
    r"(?P<interview>собес(?:а|у|ом|е|ы)?|собеседовани[еяюи]м?)|"
    r"(?P<defence>защит(?:а|ы|у|е|ой|ить)\s+(?:лаб\w*|курсач\w*|курсов\w*|вкр|проект\w*)))" + _END_RU, re.I)

_REPLY_HIGH = {"важно", "!", "!!", "срочно", "обязательно", "важное"}
_REPLY_LOW = {"не горит", "не срочно", "неважно", "не важно", "если успею", "не обязательно"}
_REPLY_PLAIN = {"обычное", "обычно", "обычный"}


def _tidy(text: str) -> str:
    text = re.sub(r"\s+([,.:;])", r"\1", text)
    text = re.sub(r"([,:;])(?:\s*[,:;])+", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip(" ,.:;-–—")


def split(text: str) -> tuple[Level | None, str]:
    """(the level the line says, the line without the word); no level: the line as it is."""
    levels: tuple[tuple[Level, re.Pattern[str]], ...] = (
        (LOW, _LOW_START), (LOW, _LOW_END), (HIGH, _HIGH_START), (HIGH, _HIGH_END))
    for level, rx in levels:
        m = rx.search(text)
        if m:
            return level, _tidy(_cut_tail(text[:m.start()] + " " + text[m.end():]))
    if _LEAD_RE.match(text) and _LEAD_RE.sub("", text).strip():
        return HIGH, _tidy(_cut_tail(_LEAD_RE.sub("", text)))
    if (cut := _cut_tail(text)) != text and cut.strip():
        return HIGH, _tidy(cut)
    return None, text


def _cut_tail(text: str) -> str:
    """«!!» or a mark at the end goes, unless it ends a link («https://ex.com/a!!»)."""
    if _URL_END_RE.search(text.rstrip()):
        return text
    return _TAIL_RE.sub("", text)


def of_kind(text: str, kinds: Collection[str] | None = None) -> Level | None:
    """High by what the deed is: his экзамен, зачёт, защита лабы, кр, собес(едование), named first; kinds — the words
    of important_kinds he keeps (None: all of KINDS)."""
    m = _KIND_RE.search(text)
    if m is None or m.lastgroup is None:
        return None
    return HIGH if kinds is None or KINDS[m.lastgroup] in kinds else None


def answer(reply: str) -> Level | Literal[""] | None:
    """A whole reply that names a level: high, low, "" (ordinary: the key goes); None — another reply."""
    said = " ".join(reply.lower().replace("ё", "е").split())
    said = said if said in ("!", "!!") else said.strip(" .!")
    if said in _REPLY_HIGH:
        return HIGH
    if said in _REPLY_LOW:
        return LOW
    if said in _REPLY_PLAIN:
        return ""
    return None


def rank(meta: Mapping[str, object]) -> int:
    """Within one place of a list (a day's undated deeds, one time): high first, low last."""
    level = meta.get(KEY)
    return 0 if level == HIGH else 2 if level == LOW else 1


def mark(meta: Mapping[str, object]) -> str:
    """«! » before the name of a high deed in his own lists; never in the groupmates' chat."""
    return "! " if meta.get(KEY) == HIGH else ""


def is_low(meta: Mapping[str, object]) -> bool:
    return meta.get(KEY) == LOW
