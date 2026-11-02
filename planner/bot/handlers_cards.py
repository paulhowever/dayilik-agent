"""Card buttons (c:<action>:<item_id>[:<stage>])."""

from __future__ import annotations

import asyncio
import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery, ForceReply, Message

from planner.bot.convert import thread_of
from planner.context import AppContext
from planner.services.actions import ItemNotFound
from planner.services.cards import card_version
from planner.services.dispatch import DATE_HINT, TIME_HINT

CARD_LOCKS = "cards:locks"  # ctx.extras: item id -> lock of its ↩️ and «Перенести»

log = logging.getLogger(__name__)
TOASTS = {
    "acc": "Принято", "rej": "Отклонено", "done": "Отмечено", "undo": "Откатываю",
    "post": "Переношу на завтра", "time": "Жду ответ", "date": "Жду ответ",
}

PROMPTS = {
    "time": "Напиши время ответом: 14:30, 14:30–16:00 или «весь день».",
    "date": "Напиши дату ответом: 9.11, 9 нояб, пт, завтра, +3.",
}


async def card_action(ctx: AppContext, action: str, item_id: int, *, chat_id: int, thread_id: int | None,
                      card_msg_id: int, extra: str | None = None) -> str:
    """Apply a card button. Returns the toast text. Kept free of aiogram types for tests."""
    if action in PROMPTS:
        prompt_id = await ctx.tg.send(
            PROMPTS[action], thread_id=thread_id, reply_to=card_msg_id, chat_id=chat_id,
            kb=ForceReply(selective=False, input_field_placeholder=TIME_HINT if action == "time" else DATE_HINT),
        )
        await ctx.pending.add(chat_id, prompt_id, action, item_id)
        return "Жду ответ"
    if action == "acc":
        await ctx.actions.accept(item_id)
        return "Принято"
    if action == "rej":
        await ctx.actions.reject(item_id)
        return "Отклонено"
    if action == "done":
        # extra = the stage the card showed ("-" = none): a second tap on a stale card does nothing.
        expected = None if extra is None else ("" if extra == "-" else extra)
        await ctx.actions.done(item_id, expected_stage=expected)
        return "Отмечено"
    if action in ("undo", "post"):
        locks = ctx.extras.setdefault(CARD_LOCKS, {})
        async with locks.setdefault(item_id, asyncio.Lock()):  # the second of a double tap sees the first's work
            if extra is not None and card_version(await ctx.actions.get(item_id)) != extra:
                return "Карточка устарела"
            if action == "undo":
                restored = await ctx.actions.undo(item_id=item_id)
                return "Откатил" if restored else "Нечего откатывать"
            await ctx.actions.postpone(item_id, 1)
            return "Перенёс на завтра"
    return "Неизвестная кнопка"


async def on_card_button(query: CallbackQuery, ctx: AppContext) -> None:
    parts = (query.data or "").split(":")
    message = query.message if isinstance(query.message, Message) else None
    if message is None or len(parts) < 3 or not parts[2].isdigit():
        await query.answer("Карточка устарела")
        return
    action = parts[1]
    # Answer first: calendar I/O may take longer than Telegram waits for a callback answer.
    await query.answer(TOASTS.get(action, ""))
    try:
        await card_action(
            ctx, action, int(parts[2]), chat_id=message.chat.id, thread_id=thread_of(message),
            card_msg_id=message.message_id, extra=parts[3] if len(parts) > 3 else None,
        )
    except ItemNotFound:
        log.info("button for a missing item")


def build_router() -> Router:
    """Card buttons.
    A fresh router per call: an aiogram router can be attached to one dispatcher only."""
    router = Router(name="core-cards")
    router.callback_query.register(on_card_button, F.data.startswith("c:"))
    return router
