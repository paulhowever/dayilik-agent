"""Shared helpers: week bounds, recurrence expansion, source links."""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from html import escape
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

from planner.models import STAGE_LABELS, Item, Stage
from planner.text.links import message_link

log = logging.getLogger(__name__)


def week_monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def day_start(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time(), tzinfo=tz)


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


def occurrences(item: Item, start: date, end: date, tz: ZoneInfo) -> list[datetime]:
    if item.start_at is None:
        return []
    first = item.start_at.astimezone(tz)
    rule = item.meta.get("rrule")
    if rule:
        try:
            series = rrulestr(str(rule), dtstart=first.replace(tzinfo=None), ignoretz=True)
            lo = datetime.combine(start, time())
            hi = datetime.combine(end, time()) - timedelta(microseconds=1)
            return [d.replace(tzinfo=tz) for d in series.between(lo, hi, inc=True)]
        except (ValueError, TypeError):
            log.warning("bad rrule on item %s", item.id)
    return [first] if start <= first.date() < end else []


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
