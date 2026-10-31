
from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery, ForceReply, Message

from planner.bot.convert import thread_of
from planner.context import AppContext
from planner.services.actions import ItemNotFound
from planner.services.dispatch import DATE_HINT, TIME_HINT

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
        item = await ctx.actions.accept(item_id)
        await ctx.cards.maybe_offer_auto(item, thread_id=thread_id)
        return "Принято"
    if action == "rej":
        item = await ctx.actions.reject(item_id)
        await ctx.cards.maybe_offer_auto(item, thread_id=thread_id)
        return "Отклонено"
    if action == "done":
        # extra = the stage the card showed ("-" = none): a second tap on a stale card does nothing.
        expected = None if extra is None else ("" if extra == "-" else extra)
        await ctx.actions.done(item_id, expected_stage=expected)
        return "Отмечено"
    if action == "undo":
        restored = await ctx.actions.undo(item_id=item_id)
        return "Откатил" if restored else "Нечего откатывать"
    if action == "post":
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


async def on_auto_offer(query: CallbackQuery, ctx: AppContext) -> None:
    _, choice, key = (query.data or "").split(":", 2)
    category = await ctx.cards.category_for_key(key)
    if category is None:
        await query.answer("…")
        return
    await ctx.cards.set_auto(category, choice == "on")
    if isinstance(query.message, Message):
        note = "…" if choice == "on" else "…"
        await ctx.tg.edit(query.message.message_id, note, chat_id=query.message.chat.id)
    await query.answer()


def build_router() -> Router:
    router = Router(name="core-cards")
    router.callback_query.register(on_card_button, F.data.startswith("c:"))
    router.callback_query.register(on_auto_offer, F.data.startswith("auto:"))
    return router
