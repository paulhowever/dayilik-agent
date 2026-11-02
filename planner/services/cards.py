"""Card rendering and lifecycle: one bot message with buttons per item."""

from __future__ import annotations

import hashlib
import logging
from html import escape
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.models import STAGE_LABELS, Item, ItemStatus, ItemType, Stage
from planner.repo.cards import Card
from planner.text.dates import fmt_when

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

TYPE_LABELS = {
    ItemType.EVENT: ("🗓", "событие"),
    ItemType.DEADLINE: ("⏰", "дедлайн"),
    ItemType.TASK: ("☑️", "задача"),
    ItemType.NOTE: ("📝", "заметка"),
}


def card_version(item: Item) -> str:
    """What a card showed, in 6 characters: ↩️ and «Перенести» from a card the item has since changed under are
    stale (a double tap undoes one step, moves one day)."""
    shown = f"{item.status}|{item.start_at}|{item.end_at}|{item.all_day}|{item.stage}|{item.topic}|{item.title}"
    return hashlib.sha1(shown.encode()).hexdigest()[:6]


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


class CardService:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    def render(self, item: Item) -> tuple[str, InlineKeyboardMarkup]:
        icon, label = TYPE_LABELS[item.type]
        today = self.ctx.clock.today()
        lines = [f"{icon} <b>{escape(item.title)}</b>"]
        if item.type == ItemType.NOTE and item.start_at is None:
            lines.append(label)
        else:
            lines.append(f"{label} · {fmt_when(item.start_at, item.end_at, item.all_day, today)}")
        extra = []
        if item.subject:
            extra.append(escape(item.subject))
        if item.stage:
            extra.append(f"стадия: {STAGE_LABELS.get(Stage(item.stage), item.stage)}")
        if extra:
            lines.append(" · ".join(extra))
        tail = []
        if item.topic:
            tail.append(f"#{escape(item.topic)}")
        if item.meta.get("forward_from"):
            tail.append(f"↪️ от {escape(str(item.meta['forward_from']))}")
        if tail:
            lines.append(" ".join(tail))

        rows: list[list[InlineKeyboardButton]]
        iid = item.id
        if item.status == ItemStatus.PROPOSED:
            if float(item.meta.get("confidence", 1.0)) < 0.5:
                lines.append("❓ не уверен в разборе, проверь")
            rows = [
                [_btn("Принять", f"c:acc:{iid}"), _btn("Время", f"c:time:{iid}"),
                 _btn("Дата", f"c:date:{iid}"), _btn("Отклонить", f"c:rej:{iid}")],
            ]
        elif item.status == ItemStatus.ACTIVE:
            in_cal = item.calendar_uid is not None
            status = "✅ в календаре" if in_cal else "✅ принято"
            if item.meta.get("calendar_pending"):
                status = "✅ принято, календарь недоступен — повторю позже"
            elif item.meta.get("calendar_failed"):
                status = "✅ принято, в календарь не записалось"
            lines.append(status)
            done_label = "Стадия ✓" if item.stage in (Stage.DO, Stage.DEFEND) else "Сделано"
            rows = [
                [_btn("Время", f"c:time:{iid}"), _btn("Дата", f"c:date:{iid}"),
                 _btn(done_label, f"c:done:{iid}:{item.stage or '-'}"),
                 _btn("↩️", f"c:undo:{iid}:{card_version(item)}")],
            ]
        elif item.status == ItemStatus.DONE:
            lines.append("✔️ сделано")
            rows = [[_btn("↩️ Вернуть", f"c:undo:{iid}:{card_version(item)}")]]
        else:
            lines.append("✖️ снято")
            rows = [[_btn("↩️ Вернуть", f"c:undo:{iid}:{card_version(item)}")]]
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    async def show(self, item: Item, *, chat_id: int, thread_id: int | None, reply_to: int | None) -> Card:
        text, kb = self.render(item)
        msg_id = await self.ctx.tg.send(text, thread_id=thread_id, kb=kb, reply_to=reply_to, chat_id=chat_id)
        state = "accepted" if item.status == ItemStatus.ACTIVE else "shown"
        assert item.id is not None
        return await self.ctx.cards_repo.insert(chat_id, msg_id, item.id, item.category, state=state)

    async def refresh(self, item: Item) -> None:
        if item.id is None:
            return
        for card in await self.ctx.cards_repo.for_item(item.id):
            state = card.state
            if item.status == ItemStatus.PROPOSED:
                state = "shown"
            elif item.status == ItemStatus.ACTIVE and card.state == "shown":
                state = "accepted"
            # DROPPED keeps the state: only Actions.reject marks a card rejected (edits don't skew stats).
            if state != card.state:
                await self.ctx.cards_repo.set_state(card.id, state)
            text, kb = self.render(item)
            try:
                await self.ctx.tg.edit(card.bot_msg_id, text, kb=kb, chat_id=card.chat_id)
            except LookupError:
                log.info("card %s can no longer be edited", card.id)
