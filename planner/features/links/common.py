"""Shared helpers: week bounds, recurrence expansion, source links."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from html import escape

from planner.models import STAGE_LABELS, Item, Stage
from planner.text.links import message_link

log = logging.getLogger(__name__)


def week_monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def source_link(item: Item) -> str | None:
    if item.source_chat_id and item.source_msg_id:
        return message_link(item.source_chat_id, item.source_msg_id, item.source_thread_id)
    return None


def linked(text: str, url: str | None) -> str:
    """Escaped text, wrapped in a link when there is one."""
    if not url:
        return escape(text)
    return f'<a href="{escape(url, quote=True)}">{escape(text)}</a>'


def item_title_html(item: Item, *, limit: int = 80) -> str:
    title = item.title if len(item.title) <= limit else item.title[: limit - 1] + "…"
    return linked(title, source_link(item))


def stage_label(item: Item) -> str | None:
    if not item.stage:
        return None
    try:
        return STAGE_LABELS[Stage(item.stage)]
    except ValueError:
        return item.stage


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
