"""p:* buttons: p:done:<id>, p:tmr:<id>, p:drop:<id>, p:snz:<id>:<days>, p:mood:<1-5>[:<yyyymmdd>],
p:rdone/rskip:<id>[:<yyyymmdd>] (the day travels in the button: a prompt held back by quiet hours has no row).

press() takes plain values (no aiogram update), so tests call it directly. Double clicks are harmless: presses run
one at a time, an answered line is not applied again, and «На завтра» never moves an item past tomorrow.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from planner.features.proactive import routines, store
from planner.features.proactive.common import occurrences, planned_day
from planner.features.proactive.prompts import ITEM_ACTIONS, refresh_prompt
from planner.models import ItemStatus, stage_label
from planner.services.actions import ItemNotFound
from planner.services.bus import EveningDone
from planner.text.dates import fmt_day

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

STALE = "Кнопка устарела"
MAX_SNOOZE_DAYS = 30
EVENING_KINDS = ("evening", "check")  # lines of the evening message: «Сделано» there is praised (EveningDone)
_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    if loop not in _LOCKS:
        _LOCKS[loop] = asyncio.Lock()
    return _LOCKS[loop]


def _parse_day(raw: str | None) -> date | None:
    try:
        return datetime.strptime(raw, "%Y%m%d").date() if raw else None
    except ValueError:
        return None


async def _day(ctx: AppContext, raw: str | None, chat_id: int, msg_id: int | None) -> tuple[date, bool]:
    """The day a prompt is about (from the button, else the stored prompt, else today); True when it is stored."""
    prompt = await store.load_prompt(ctx.db, chat_id, msg_id) if msg_id is not None else None
    return _parse_day(raw) or (prompt.day if prompt else ctx.clock.today()), prompt is not None


async def _mood(ctx: AppContext, raw: str, chat_id: int, msg_id: int | None, day_raw: str | None) -> str:
    if not raw.isdigit() or not 1 <= int(raw) <= 5:
        return STALE
    score = int(raw)
    day, stored = await _day(ctx, day_raw, chat_id, msg_id)  # an answer after midnight still rates the reviewed day
    await store.save_day_score(ctx.db, day, score, ctx.clock.now())
    if stored and msg_id is not None:
        await store.set_mood(ctx.db, chat_id, msg_id, score)
        await refresh_prompt(ctx, chat_id, msg_id)
    return f"Оценка {score} записана"


async def _apply(ctx: AppContext, action: str, item_id: int, arg: str | None) -> tuple[str, str, str]:
    """Run the action. Returns (answer, note for the line, toast)."""
    item = await ctx.actions.get(item_id)
    if item.status != ItemStatus.ACTIVE:
        return "closed", "уже закрыто", "Пункт уже закрыт"
    today = ctx.clock.today()
    if action == "done" and item.meta.get("rrule"):
        # A series is never closed by «Сделано» (a monthly payment would vanish for good): mark the occurrence.
        upcoming = occurrences(ctx, item, today - timedelta(days=1), today + timedelta(days=62))
        day = next((d for d in upcoming if d >= today), upcoming[0] if upcoming else today)
        await routines.mark(ctx.db, item_id, day, "done", ctx.clock.now())
        return "done", f"✔️ сделано ({fmt_day(day)})", "Отмечено"
    if action == "done":
        saved = await ctx.actions.done(item_id)
        if saved.status == ItemStatus.DONE:
            return "done", "✔️ сделано", "Отмечено"
        label = stage_label(saved.stage) if saved.stage else "следующая стадия"
        return "stage", f"➡️ дальше: {label}", f"Стадия: {label}"
    if action == "tmr":
        tomorrow = today + timedelta(days=1)
        planned = planned_day(ctx, item)
        if planned is None or planned < tomorrow:
            await ctx.actions.postpone(item_id, (tomorrow - (planned or today)).days)
        return "tomorrow", f"➡️ на {fmt_day(tomorrow)}", "Перенёс на завтра"
    if action == "drop":
        await ctx.actions.drop(item_id)
        return "drop", "✖️ снято", "Снято"
    if action == "snz":
        days = int(arg) if arg and arg.isdigit() else 1
        remind_on = today + timedelta(days=max(1, min(days, MAX_SNOOZE_DAYS)))
        await store.add_snooze(ctx.db, item_id, remind_on)
        return "snooze", f"🔔 напомню {fmt_day(remind_on)}", f"Напомню {fmt_day(remind_on)}"
    raise ValueError(action)


async def _routine_day(ctx: AppContext, action: str, item_id: int, chat_id: int, msg_id: int | None,
                       day_raw: str | None) -> str:
    """One day of a routine: «Сделано» / «Пропустить» never touch the series itself."""
    try:
        item = await ctx.actions.get(item_id)
    except ItemNotFound:
        return "Пункт не найден"
    if item.status != ItemStatus.ACTIVE:
        return "Рутина уже убрана"
    day, _ = await _day(ctx, day_raw, chat_id, msg_id)
    done = action == "rdone"
    await routines.mark(ctx.db, item_id, day, "done" if done else "skipped", ctx.clock.now())
    await store.answer(ctx.db, chat_id, msg_id, item_id, "done" if done else "skipped",
                       "✔️ сделано" if done else "⏭ пропущено")
    if msg_id is not None:
        await refresh_prompt(ctx, chat_id, msg_id)
    return "Отмечено" if done else "Пропустил"


async def press(ctx: AppContext, data: str, *, chat_id: int, msg_id: int | None) -> str:
    """Handle one p:* button press. Returns the toast text."""
    async with _lock():  # a double tap must not advance a stage twice
        return await _press(ctx, data, chat_id=chat_id, msg_id=msg_id)


async def _press(ctx: AppContext, data: str, *, chat_id: int, msg_id: int | None) -> str:
    parts = data.split(":")
    if len(parts) < 3 or parts[0] != "p":
        return STALE
    action, raw = parts[1], parts[2]
    arg = parts[3] if len(parts) > 3 else None
    if action == "mood":
        return await _mood(ctx, raw, chat_id, msg_id, arg)
    if action not in ITEM_ACTIONS or not raw.isdigit():
        return STALE
    item_id = int(raw)
    offer = await store.find_offer(ctx.db, chat_id, msg_id, item_id) if msg_id is not None else None
    if offer is not None and offer.answer:
        return "Уже отмечено"
    if action in ("rdone", "rskip"):
        return await _routine_day(ctx, action, item_id, chat_id, msg_id, arg)
    try:
        answer, note, toast = await _apply(ctx, action, item_id, arg)
    except ItemNotFound:
        return "Пункт не найден"
    await store.answer(ctx.db, chat_id, msg_id, item_id, answer, note)
    if msg_id is not None:
        await refresh_prompt(ctx, chat_id, msg_id)
        if answer == "done" and offer is not None and offer.kind in EVENING_KINDS:
            await ctx.bus.publish(EveningDone(await ctx.actions.get(item_id)))
    return toast
