"""Shared helpers: delivery (proactive or direct reply), item dates incl. recurring ones, line bits."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardMarkup

from planner.services.agenda import (  # noqa: F401 - re-exported for the proactive modules
    DAY_TYPES,
    active_between,
    day_start,
    hhmm,
    occurrences,
    planned_day,
)
from planner.text.dates import MONTH_SHORT

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

SUMMARY = "summary"


@dataclass(frozen=True)
class Target:
    """A direct reply to the owner's command. No target means a proactive message via the notifier."""

    chat_id: int
    thread_id: int | None
    reply_to: int | None = None


async def deliver(
    ctx: AppContext, kind: str, text: str, kb: InlineKeyboardMarkup | None = None, target: Target | None = None
) -> tuple[int, int] | None:
    """Send and return (chat_id, msg_id); None when the notifier suppressed or deferred the message."""
    if target is None:
        msg_id = await ctx.notifier.send(kind, text, topic=SUMMARY, kb=kb, mute_topic=SUMMARY)
        if msg_id is None:
            return None
        return int(ctx.tg.chat_id or ctx.chat_id or 0), msg_id
    msg_id = await ctx.tg.send(text, thread_id=target.thread_id, kb=kb, reply_to=target.reply_to,
                               chat_id=target.chat_id)
    return target.chat_id, msg_id


# --- dates: services/agenda (one implementation for every feature) ------------------------------

# --- text bits ----------------------------------------------------------------------------------

def left_text(days: int) -> str:
    if days == 0:
        return "сегодня"
    if days == 1:
        return "завтра"
    if days > 1:
        return f"через {days} дн."
    return f"просрочен на {-days} дн."


def matches_word(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "матч"
    return "матча" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "матчей"


def one_line(text: str) -> str:
    return " ".join(text.split())


def week_range(monday: date) -> str:
    """'19–25 окт' or '26 окт – 1 нояб'."""
    sunday = monday + timedelta(days=6)
    if monday.month == sunday.month:
        return f"{monday.day}–{sunday.day} {MONTH_SHORT[sunday.month - 1]}"
    return f"{monday.day} {MONTH_SHORT[monday.month - 1]} – {sunday.day} {MONTH_SHORT[sunday.month - 1]}"
