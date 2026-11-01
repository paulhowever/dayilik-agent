"""t.me/c links to messages in the private planner group, an item's title linked to its message; the id of a
Google Sheets link."""

from __future__ import annotations

import re
from html import escape
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.models import Item

SHEET_RE = re.compile(r"docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]{20,})")


def sheet_id(url: str) -> str | None:
    """The spreadsheet id of a docs.google.com/spreadsheets link (a watched sign-up sheet), None for anything else."""
    m = SHEET_RE.search(url)
    return m.group(1) if m else None


def internal_chat_id(chat_id: int) -> str:
    s = str(chat_id)
    return s[4:] if s.startswith("-100") else str(abs(chat_id))


def message_link(chat_id: int, msg_id: int, thread_id: int | None = None) -> str | None:
    """None outside a supergroup or channel (the owner's private chat): t.me/c opens nothing there."""
    if not str(chat_id).startswith("-100"):
        return None
    base = f"https://t.me/c/{internal_chat_id(chat_id)}"
    return f"{base}/{thread_id}/{msg_id}" if thread_id else f"{base}/{msg_id}"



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
