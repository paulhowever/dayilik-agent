
from __future__ import annotations

import re
from datetime import date
from html import escape
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton

from planner.models import Item, ItemStatus, ItemType
from planner.services import capture
from planner.services.chat_actions.base import Prepared, Proposed
from planner.services.chat_actions.done import items_matched
from planner.services.chat_actions.move import THIS_RE, THIS_WINDOW, move
from planner.text.dates import fmt_day
from planner.text.ru import clip

if TYPE_CHECKING:
    from planner.context import AppContext

REMOVE_RE = re.compile(r"\b(?:удали|удалить|удалите|убери|уберите|убрать|сотри|вычеркни|выкинь)\b")
DATE_WORDS_RE = re.compile(r"…")
SAME_BUTTONS = 2


def removes(question: str) -> bool:
    """«убери», «удали клк», «просто убери»: the item off the plan, not «убери дату» (that is «без даты»)."""
    low = question.lower().replace("ё", "е")
    return bool(REMOVE_RE.search(low)) and not DATE_WORDS_RE.search(low)


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    found = await items_matched(ctx, p.arg)
    if not found and THIS_RE.search(question):
        found = await capture.last_recorded(ctx, since=ctx.clock.now() - THIS_WINDOW)
    if not found:
        return Prepared(f"Не нашёл в плане «{escape(p.arg)}». Напиши, как дело названо в плане.")
    item = found[0]
    return Prepared(proposed=Proposed("drop", str(item.id)),
                    closing=f"<b>Убрать из плана?</b> {capture.line(ctx, item, topic=False)} · "
                            f"{escape(item.topic or '')}")


async def apply(ctx: AppContext, p: Proposed) -> str:
    item = await ctx.items.get(int(p.arg))
    if item is None or item.id is None or item.status != ItemStatus.ACTIVE:
        return "<i>уже закрыто</i>"
    await ctx.actions.drop(item.id)
    return "🗑 <i>убрал из плана</i>"


# --- the same item on another day ------------------------------------------------------------------------------

def _day(ctx: AppContext, item: Item) -> date | None:
    return ctx.clock.local(item.start_at).date() if item.start_at else None


async def same_items(ctx: AppContext, created: list[Item]) -> list[tuple[Item, Item]]:
    """(new, old): a new dated item whose title names an open item of the same topic on another day — the same
    deed, moved (клк is коллок). Classes from my.itmo are never «the same»."""
    pairs: list[tuple[Item, Item]] = []
    new_ids = {i.id for i in created}
    for new in created:
        if new.type == ItemType.NOTE or new.start_at is None or len(pairs) >= SAME_BUTTONS:
            continue
        for old in await items_matched(ctx, new.title):
            if (old.id not in new_ids and old.topic == new.topic and old.start_at is not None
                    and _day(ctx, old) != _day(ctx, new) and not old.meta.get("schedule_key")):
                pairs.append((new, old))
                break
    return pairs


async def same_button(ctx: AppContext, new: Item, old: Item) -> InlineKeyboardButton:
    action_id = await ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, ?)",
                                     ("same", f"{old.id} {new.id}", ctx.clock.now().isoformat()))
    day = _day(ctx, new)
    title = clip(old.title, 24, squash=True)
    return InlineKeyboardButton(text=f"🔁 это «{title}» → {fmt_day(day) if day else ''}",
                                callback_data=f"ia:{action_id}:y")


async def apply_same(ctx: AppContext, p: Proposed) -> str:
    old_id, new_id = (int(x) for x in p.arg.split())
    old, new = await ctx.items.get(old_id), await ctx.items.get(new_id)
    if old is None or new is None or old.status != ItemStatus.ACTIVE or (day := _day(ctx, new)) is None:
        return "<i>уже закрыто</i>"
    await move(ctx, old_id, None, False, day)
    if new.status == ItemStatus.ACTIVE:
        await ctx.actions.drop(new_id)
    return f"✅ <i>перенёс «{escape(clip(old.title, 40, squash=True))}» на {fmt_day(day)}, второй пункт убрал</i>"
