"""Shared helpers: week bounds, recurrence expansion, source links."""

from __future__ import annotations

import logging
from datetime import date

from planner.text.dates import week_monday as _week_monday
from planner.text.links import item_title_html, linked, source_link

__all__ = ["item_title_html", "linked", "source_link"]  # shared with schedule/itmo: they live in text/links

log = logging.getLogger(__name__)


def week_monday(day: date) -> date:
    return _week_monday(day)



def strip_links(text: str, spans: list[tuple[int, int]]) -> str:
    """Text with the given character spans removed and whitespace collapsed."""
    out, pos = [], 0
    for s, e in sorted(spans):
        out.append(text[pos:s])
        pos = max(pos, e)
    out.append(text[pos:])
    return " ".join("".join(out).split())


def is_only_noise(text: str) -> bool:
    """True when nothing but punctuation and spaces is left (a link-only message)."""
    return not any(ch.isalnum() for ch in text)
