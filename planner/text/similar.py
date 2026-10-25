
from __future__ import annotations

import re

_WORD_RE = re.compile(r"[0-9a-zа-я]+")
_STEM = 4


def title_key(title: str) -> frozenset[str]:
    """Order-free word stems of a title; digits stay whole («лаба 2» ≠ «лаба 3»)."""
    words = _WORD_RE.findall(title.lower().replace("ё", "е"))
    return frozenset(w if w.isdigit() else w[:_STEM] for w in words if w.isdigit() or len(w) >= 2)


def same_title(a: str, b: str) -> bool:
    ka, kb = title_key(a), title_key(b)
    return bool(ka) and ka == kb


def close_title(a: str, b: str) -> bool:
    """One title's stems contain the other's: used only together with an identical start time."""
    ka, kb = title_key(a), title_key(b)
    return bool(ka) and bool(kb) and (ka <= kb or kb <= ka)
