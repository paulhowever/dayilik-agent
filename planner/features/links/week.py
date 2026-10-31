
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from aiogram.exceptions import TelegramBadRequest

from planner.features.links.common import day_start, item_title_html, occurrences, stage_label, week_monday
from planner.models import Item, ItemStatus, ItemType
from planner.services.bus import ItemEvent
from planner.text.dates import MONTH_SHORT, WEEKDAY_UPPER, fmt_day

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

PIN_KEY = "week_pin_msg_id"
HOT_DAYS = 7
MAX_PER_DAY = 12
MAX_HOT = 15
EXTRAS_KEY = "links.week"


def visible(item: Item | None) -> bool:
    return (
        item is not None and item.status == ItemStatus.ACTIVE and item.start_at is not None
        and item.type != ItemType.NOTE
    )


def affects_week(event: ItemEvent) -> bool:
    return visible(event.item) or visible(event.before)


def _short(d: date) -> str:
    return f"{d.day} {MONTH_SHORT[d.month - 1]}"


def _range(monday: date) -> str:
    sunday = monday + timedelta(days=6)
    if monday.month == sunday.month:
        return f"{monday.day}–{_short(sunday)}"
    return f"{_short(monday)} – {_short(sunday)}"


def _icon(item: Item) -> str:
    if item.type == ItemType.DEADLINE:
        return "⏰ "
    if item.topic == "gym" and item.type in (ItemType.EVENT, ItemType.TASK):
        return "💪 "
    return ""


def _entry(item: Item, when: datetime) -> tuple[tuple, str]:
    timed = not item.all_day
    prefix = f"{when:%H:%M} " if timed else ""
    line = f"• {prefix}{_icon(item)}{item_title_html(item)}"
    stage = stage_label(item)
    if stage:
        line += f" · {stage}"
    key = (1 if timed else 0, when.time() if timed else None, item.title.lower())
    return key, line


async def _active_dated(ctx: AppContext, start: datetime, end: datetime) -> list[Item]:
    rows = await ctx.db.fetchall(
        "SELECT * FROM items WHERE status = 'active' AND type != 'note' AND start_at IS NOT NULL"
        " AND start_at < ? AND (start_at >= ? OR meta LIKE '%\"rrule\"%') ORDER BY start_at, id",
        (end.isoformat(), start.isoformat()),
    )
    return [Item.from_row(r) for r in rows]


async def week_days(ctx: AppContext, monday: date) -> dict[date, list[str]]:
    tz = ctx.clock.tz
    end = monday + timedelta(days=7)
    per_day: dict[date, list[tuple[tuple, str]]] = {}
    for item in await _active_dated(ctx, day_start(monday, tz), day_start(end, tz)):
        for when in occurrences(item, monday, end, tz):
            per_day.setdefault(when.date(), []).append(_entry(item, when))
    return {d: [line for _, line in sorted(entries, key=lambda e: e[0])] for d, entries in per_day.items()}


async def hot_lines(ctx: AppContext, today: date) -> list[str]:
    tz = ctx.clock.tz
    items = await ctx.items.query(
        statuses=[ItemStatus.ACTIVE], types=[ItemType.DEADLINE],
        start_from=day_start(today, tz), start_before=day_start(today + timedelta(days=HOT_DAYS + 1), tz),
    )
    lines = []
    for item in items:
        assert item.start_at is not None
        due = ctx.clock.local(item.start_at).date()
        line = f"• {fmt_day(due, today)} — {item_title_html(item)}"
        stage = stage_label(item)
        if stage:
            line += f" · {stage}"
        lines.append(line)
    return lines


async def render_week(ctx: AppContext) -> str:
    today = ctx.clock.today()
    monday = week_monday(today)
    days = await week_days(ctx, monday)
    lines = [f"…{_range(monday)}</b>"]
    for i in range(7):
        d = monday + timedelta(days=i)
        header = f"<b>{WEEKDAY_UPPER[i]}</b> · {_short(d)}" + (" · сегодня" if d == today else "")
        lines += ["", header]
        entries = days.get(d, [])
        if len(entries) > MAX_PER_DAY:
            entries = entries[:MAX_PER_DAY] + [f"…{len(entries) - MAX_PER_DAY}"]
        lines += entries or ["—"]
    hot = await hot_lines(ctx, today)
    if len(hot) > MAX_HOT:
        hot = hot[:MAX_HOT] + [f"…{len(hot) - MAX_HOT}"]
    lines += ["", "…"]
    lines += hot or ["…"]
    return "\n".join(lines)


class WeekBoard:

    def __init__(self, delay: float | None = 3.0) -> None:
        self.delay = delay
        self.dirty = False
        self._task: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._lock = asyncio.Lock()
        self._last_text: str | None = None

    def touch(self, ctx: AppContext) -> None:
        self.dirty = True
        if self.delay is None or self._task is not None:
            return
        task = asyncio.create_task(self._later(ctx))
        self._task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _later(self, ctx: AppContext) -> None:
        await asyncio.sleep(self.delay or 0)
        self._task = None
        try:
            await self.refresh(ctx)
        except Exception:
            log.exception("week board refresh failed")

    async def flush(self, ctx: AppContext) -> None:
        """Wait for a scheduled refresh, or run a pending one now."""
        if self._task is not None:
            await self._task
        if self.dirty:
            await self.refresh(ctx)

    async def refresh(self, ctx: AppContext) -> int:
        if not await ctx.kv.get("week_board"):
            return 0
        async with self._lock:
            self.dirty = False
            text = await render_week(ctx)
            msg_id = await ctx.kv.get(PIN_KEY)
            if msg_id and text == self._last_text:
                return int(msg_id)
            if msg_id:
                try:
                    await ctx.tg.edit(int(msg_id), text)
                    self._last_text = text
                    return int(msg_id)
                except (TelegramBadRequest, LookupError):
                    log.info("week message %s is gone, sending a new one", msg_id)
            new_id = await ctx.tg.send(text, thread_id=await ctx.thread_for("summary"))
            await ctx.kv.set(PIN_KEY, new_id)
            self._last_text = text
            try:
                await ctx.tg.pin(new_id)
            except Exception:  # noqa: BLE001 - the board is sent; a missing pin right is not an error
                log.warning("could not pin the week message (bot is not an admin?)")
            return new_id


def board(ctx: AppContext) -> WeekBoard:
    existing = ctx.extras.get(EXTRAS_KEY)
    if existing is None:
        existing = ctx.extras[EXTRAS_KEY] = WeekBoard(None)
    return existing


async def week_job(ctx: AppContext) -> None:
    await board(ctx).refresh(ctx)
