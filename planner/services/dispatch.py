
from __future__ import annotations

from collections.abc import Awaitable, Callable
from html import escape
from typing import TYPE_CHECKING

from planner.models import IncomingMessage
from planner.repo.small import PendingInput
from planner.text.dates import fmt_day, parse_date_input, parse_time_input

if TYPE_CHECKING:
    from planner.context import AppContext

PendingHandler = Callable[["AppContext", PendingInput, IncomingMessage], Awaitable[None]]

UNDO_WORDS = {"отмена", "отмени", "отменить", "откат", "undo"}
TIME_HINT = "Не понял время. Примеры: 14:30, 14:30–16:00, весь день."
DATE_HINT = "Не понял дату. Примеры: 9.11, 9 нояб, пт, завтра, +3."


async def handle_time_reply(ctx: AppContext, pending: PendingInput, msg: IncomingMessage) -> None:
    ti = parse_time_input(msg.text)
    if ti is None or pending.item_id is None:
        await ctx.tg.send(TIME_HINT, thread_id=msg.thread_id, reply_to=msg.msg_id, chat_id=msg.chat_id)
        return
    await ctx.pending.delete(pending.id)
    await ctx.actions.set_time(pending.item_id, ti)
    await ctx.tg.edit(pending.prompt_msg_id, "🕒 время обновлено", chat_id=msg.chat_id)


async def handle_date_reply(ctx: AppContext, pending: PendingInput, msg: IncomingMessage) -> None:
    day = parse_date_input(msg.text, ctx.clock.today())
    if day is None or pending.item_id is None:
        await ctx.tg.send(DATE_HINT, thread_id=msg.thread_id, reply_to=msg.msg_id, chat_id=msg.chat_id)
        return
    await ctx.pending.delete(pending.id)
    await ctx.actions.set_date(pending.item_id, day)
    await ctx.tg.edit(pending.prompt_msg_id, f"📅 дата: {fmt_day(day)}", chat_id=msg.chat_id)


CORE_PENDING: dict[str, PendingHandler] = {"time": handle_time_reply, "date": handle_date_reply}


async def reply_to_card(ctx: AppContext, item_id: int, msg: IncomingMessage) -> None:
    """Replying to a card: 'отмена' undoes, a date or a time edits the item, anything else gets a hint."""
    text = msg.text.strip().lower()
    if text in UNDO_WORDS:
        restored = await ctx.actions.undo(item_id=item_id)
        note = "↩️ откатил" if restored else "Нечего откатывать."
        await ctx.tg.send(note, thread_id=msg.thread_id, reply_to=msg.msg_id, chat_id=msg.chat_id)
        return
    day = parse_date_input(text, ctx.clock.today())
    if day is not None:
        await ctx.actions.set_date(item_id, day)
        return
    ti = parse_time_input(text)
    if ti is not None:
        await ctx.actions.set_time(item_id, ti)
        return
    await ctx.tg.send(
        f"Ответом на карточку можно написать дату, время или «отмена». Не понял: «{escape(msg.text[:40])}».",
        thread_id=msg.thread_id, reply_to=msg.msg_id, chat_id=msg.chat_id,
    )


async def mark_handled(ctx: AppContext, msg: IncomingMessage) -> None:
    await ctx.db.execute(
        "INSERT OR IGNORE INTO handled_replies (chat_id, msg_id) VALUES (?, ?)", (msg.chat_id, msg.msg_id)
    )


async def dispatch_edit(ctx: AppContext, msg: IncomingMessage) -> None:
    """Edits of commands and of replies to prompts or cards are not planner content: ignore them."""
    if msg.text.lstrip().startswith("/") or not await ctx.intake.reads(msg):
        return
    handled = await ctx.db.fetchone(
        "SELECT 1 FROM handled_replies WHERE chat_id = ? AND msg_id = ?", (msg.chat_id, msg.msg_id)
    )
    if handled is not None:
        return
    if msg.reply_to_msg_id is not None:
        if await ctx.pending.get(msg.chat_id, msg.reply_to_msg_id) is not None:
            return
        if await ctx.cards_repo.by_message(msg.chat_id, msg.reply_to_msg_id) is not None:
            return
    from planner.services import plan_input

    if await plan_input.takes(ctx, msg) and await plan_input.on_edit(ctx, msg):
        return
    await ctx.intake.handle_edit(msg)


async def dispatch_reply(ctx: AppContext, msg: IncomingMessage, *, chat: bool = False) -> bool:
    """A reply to the bot's own prompt («Время», «Собес») or card goes to its handler, wherever it was asked
    (prompts aimed at quiet topics land in «бот»). True when handled. chat: in the «бот» chat a reply to a card
    is taken only when it is a date, a time or «отмена»; anything else is a question for the chat model."""
    if msg.reply_to_msg_id is None:
        return False
    pending = await ctx.pending.get(msg.chat_id, msg.reply_to_msg_id)
    if pending is not None:
        handler = ctx.pending_handlers.get(pending.kind)
        if handler is not None:
            await mark_handled(ctx, msg)
            await handler(ctx, pending, msg)
            return True
    card = await ctx.cards_repo.by_message(msg.chat_id, msg.reply_to_msg_id)
    if card is None:
        return False
    text = msg.text.strip().lower()
    if chat and not (text in UNDO_WORDS or parse_date_input(text, ctx.clock.today()) is not None
                     or parse_time_input(text) is not None):
        return False
    await mark_handled(ctx, msg)
    await reply_to_card(ctx, card.item_id, msg)
    return True


async def dispatch_text(ctx: AppContext, msg: IncomingMessage) -> None:
    if not await ctx.intake.reads(msg):  # not even a reply to a card there: the bot does not read it, work, me...
        return
    if await dispatch_reply(ctx, msg):
        return
    from planner.services import plan_input

    if await plan_input.takes(ctx, msg):
        await plan_input.on_new(ctx, msg)
        return
    await ctx.intake.handle_message(msg)
