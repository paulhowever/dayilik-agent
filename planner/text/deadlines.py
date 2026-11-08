
from __future__ import annotations

import re
from collections.abc import Iterable

_RAW_RE = re.compile(r"[;,.\s]*\b(?:(?:soft|hard)\s+)?deadline\b[^;]*", re.IGNORECASE)
_SAID_RE = re.compile(r"…", re.IGNORECASE)
_URL_RE = re.compile(r"https?://\S+")
_SOFT_RE = re.compile(r"…", re.IGNORECASE)
_HARD_RE = re.compile(r"…", re.IGNORECASE)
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
    return m[0].rstrip(".,;)") if m else None


def raw_line(title: str) -> bool:
    return bool(_RAW_RE.search(title))
