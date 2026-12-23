"""Is this the same plan item written twice? «сдать отчёт» = «отчёт - сдать», «англ» ⊂ «английский»."""

from __future__ import annotations

import re

_WORD_RE = re.compile(r"[0-9a-zа-я]+")
_STEM = 4  # word prefix: survives case endings (задача/задачу) and short forms (англ/английский)


def title_key(title: str) -> frozenset[str]:
    """Order-free word stems of a title; digits stay whole («лаба 2» ≠ «лаба 3»)."""
    words = _WORD_RE.findall(title.lower().replace("ё", "е"))
    return frozenset(w if w.isdigit() else w[:_STEM] for w in words if w.isdigit() or len(w) >= 2)


_ENDING_RE = re.compile(r"(ами|ями|ого|его|ому|ему|ыми|ими|ой|ей|ую|юю|ая|яя|ое|ее|ые|ие|ам|ям|ах|ях|ом|ем|ов|ев|"
                        r"а|я|у|ю|ы|и|е|ь)$")


def is_ending(rest: str) -> bool:
    """`rest` is a short case ending («у» of «матану»)."""
    return _ENDING_RE.fullmatch(rest) is not None


def _word_key(title: str) -> frozenset[str]:
    """Words without a short case ending (a stem of 3+ letters stays): «задачу» = «задача», but «молоко» and
    «молоток» stay two words. Digits stay whole."""
    found = set()
    for w in _WORD_RE.findall(title.lower().replace("ё", "е")):
        if w.isdigit():
            found.add(w)
        elif len(w) >= 2:
            stem = _ENDING_RE.sub("", w)
            found.add(stem if len(stem) >= 3 else w)
    return frozenset(found)


def same_title(a: str, b: str) -> bool:
    ka, kb = _word_key(a), _word_key(b)
    return bool(ka) and ka == kb


def close_title(a: str, b: str) -> bool:
    """One title's stems contain the other's: used only together with an identical start time."""
    ka, kb = title_key(a), title_key(b)
    return bool(ka) and bool(kb) and (ka <= kb or kb <= ka)
