"""/bug and the bot's own message forwarded back: a ticket (services/tickets).

Three ways in, all in a private chat (the owner's also in his planner group): «/bug текст», «/bug» as a reply to the
bot's message, a forward of the bot's message («Это жалоба?» → «В тикет» / «Нет»). A bare /bug asks for one message
(pending_inputs). A person other than the owner gets a preview first («Отправить» / «Только жалобу»,
services/tickets.submit). The groupmates' chat and anywhere else: silence. Registered in handlers_core's router, so
before the features and the plain-text path (a forward is not read as news)."""

from __future__ import annotations

from contextlib import suppress

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandObject
from aiogram.types import (
    CallbackQuery,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageOriginUser,
)

from planner.bot.convert import thread_of
from planner.context import AppContext
from planner.services import tickets

YES, NO = "tk:y", "tk:n"


def _here(message: Message, ctx: AppContext) -> bool:
    """A private chat, or the owner's planner group; never the groupmates' chat."""
    if message.chat.type == "private":
        return True
    return ctx.runs_instance and ctx.owner.chat_id is not None and message.chat.id == ctx.owner.chat_id


def _from_bot(message: Message | None, bot: Bot) -> str | None:
    """The text of the bot's own message (replied to or forwarded), else None."""
    if message is None:
        return None
    origin = message.forward_origin
    if isinstance(origin, MessageOriginUser):
        mine = origin.sender_user.id == bot.id
    else:
        # in a private chat a message is his or this bot's: any bot's (from_user.is_bot) is ours
        mine = origin is None and message.from_user is not None and message.from_user.is_bot
    return (message.text or message.caption or "") if mine else None


async def on_bug(message: Message, command: CommandObject, ctx: AppContext, bot: Bot) -> None:
    if not _here(message, ctx):
        return
    text = (command.args or "").strip()
    quoted = _from_bot(message.reply_to_message, bot)
    photos = [message.photo[-1].file_id] if message.photo else []
    if not text and quoted is None and not photos:
        prompt = await ctx.tg.send(tickets.ASK, chat_id=message.chat.id, thread_id=thread_of(message),
                                   reply_to=message.message_id, kb=ForceReply(selective=True))
        await ctx.pending.add(message.chat.id, prompt, tickets.PENDING)
        return
    await tickets.submit(ctx, tickets.Complaint(text or tickets.NO_TEXT, quoted, photos), chat_id=message.chat.id,
                         thread_id=thread_of(message), reply_to=message.message_id)


async def is_bot_forward(message: Message, bot: Bot) -> bool:
    return message.chat.type == "private" and isinstance(message.forward_origin, MessageOriginUser) \
        and message.forward_origin.sender_user.id == bot.id


async def on_bot_forward(message: Message) -> None:
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="В тикет", callback_data=YES),
                                                InlineKeyboardButton(text="Нет", callback_data=NO)]])
    await message.reply(tickets.IS_IT, reply_markup=kb)


async def on_forward_button(query: CallbackQuery, ctx: AppContext, bot: Bot) -> None:
    """«В тикет»: the forwarded message (the one the question replies to) is the ticket; «Нет»: nothing."""
    question = query.message if isinstance(query.message, Message) else None
    quoted = _from_bot(question.reply_to_message, bot) if question is not None else None
    if question is None or query.data == NO or quoted is None:
        await query.answer()
        if question is not None:
            await ctx.tg.edit(question.message_id, tickets.NOT_IT, chat_id=question.chat.id)
        return
    await query.answer()
    complaint = tickets.Complaint(tickets.NO_TEXT, quoted)
    if ctx.runs_instance:
        answer = await tickets.file(ctx, complaint)
        await ctx.tg.edit(question.message_id, answer, chat_id=question.chat.id)
        return
    await tickets.hold_back(ctx, question.chat.id, question.message_id, complaint)  # the question becomes the preview
    await ctx.tg.edit(question.message_id, tickets.preview(complaint), chat_id=question.chat.id,
                      kb=tickets.preview_buttons())


async def on_preview_button(query: CallbackQuery, ctx: AppContext) -> None:
    """«Отправить» / «Только жалобу» under a person's preview: once; a late or a second tap only gets a toast."""
    question = query.message if isinstance(query.message, Message) else None
    complaint = await tickets.take_back(ctx, question.chat.id, question.message_id) if question is not None else None
    if question is None or complaint is None:
        await query.answer(tickets.STALE)
        return
    with suppress(TelegramAPIError):  # a press handled late: the complaint is already taken, it must be filed
        await query.answer()
    answer = await tickets.file(ctx, complaint, only=query.data == tickets.ONLY)
    await ctx.tg.edit(question.message_id, answer, chat_id=question.chat.id)


async def on_tickets(message: Message, ctx: AppContext) -> None:
    """/tickets: the owner's open ones from every folder, a guest's own."""
    main = ctx.access.main if ctx.access is not None else ctx
    await message.reply(tickets.listing(main, ctx))


async def on_ticket_button(query: CallbackQuery, ctx: AppContext) -> None:
    """The card's «Ответить» / «Закрыть» / «Молча»: the owner's only."""
    question = query.message if isinstance(query.message, Message) else None
    kind, _, number = (query.data or "").rpartition(":")
    if not ctx.runs_instance or question is None or not number.isdigit():
        await query.answer()
        return
    n = int(number)
    if kind + ":" == tickets.ANSWER:
        await query.answer()
        await tickets.ask_reply(ctx, n, question.chat.id, thread_of(question))
        return
    ok = await tickets.close(ctx, n, tell=kind + ":" == tickets.CLOSE)
    await query.answer(None if ok else tickets.NO_TICKET.format(n=n))
    if ok:
        await question.edit_reply_markup(reply_markup=None)
