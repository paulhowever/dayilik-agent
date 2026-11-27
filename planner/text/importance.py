
from __future__ import annotations

import re
from typing import Literal

Level = Literal["high", "low"]
HIGH: Level = "high"
LOW: Level = "low"
KEY = "importance"  # Item.meta[KEY]; an ordinary deed has no key

_NOT_RU = r"(?<![а-яё])"
_END_RU = r"(?![а-яё])"
_LOW_RE = re.compile(_NOT_RU + r"…"
                     + _END_RU, re.I)
_HIGH_RE = re.compile(_NOT_RU + r"…" + _END_RU, re.I)
_LEAD_RE = re.compile(r"^\s*!+\s*")
_TAIL_RE = re.compile(r"\s*!{2,}\s*$")
_KIND_RE = re.compile(_NOT_RU + r"…"
                      r"…" + _END_RU, re.I)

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
    levels: tuple[tuple[Level, re.Pattern[str]], ...] = ((LOW, _LOW_RE), (HIGH, _HIGH_RE))
    for level, rx in levels:
        m = rx.search(text)
        if m:
            return level, _tidy(_TAIL_RE.sub("", text[:m.start()] + " " + text[m.end():]))
    if _LEAD_RE.match(text) and _LEAD_RE.sub("", text).strip():
        return HIGH, _tidy(_TAIL_RE.sub("", _LEAD_RE.sub("", text)))
    if _TAIL_RE.search(text) and _TAIL_RE.sub("", text).strip():
        return HIGH, _tidy(_TAIL_RE.sub("", text))
    return None, text


def of_kind(text: str) -> Level | None:
    return HIGH if _KIND_RE.search(text) else None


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
