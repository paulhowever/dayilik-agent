"""Plain text messages and their edits. Media handlers live in the media feature."""

from __future__ import annotations

from html import escape

from aiogram import F, Router
from aiogram.types import CallbackQuery, Message

from planner.bot.convert import resolve_topic, to_incoming
from planner.context import AppContext
from planner.services import assistant, chat_actions, reminders
from planner.services.dispatch import dispatch_edit, dispatch_reply, dispatch_text
from planner.topics import CHAT_ROLES



async def topic_service(message: Message, ctx: AppContext) -> None:
    await resolve_topic(ctx, message)


async def on_text(message: Message, ctx: AppContext) -> None:
    topic = await resolve_topic(ctx, message)
    if topic in CHAT_ROLES:  # the «бот» topic and his private chat: a chat with the model, never plan lines
        text = message.text or ""
        where = {"chat_id": message.chat.id, "thread_id": message.message_thread_id}
        if message.reply_to_message is not None and await dispatch_reply(
                ctx, to_incoming(message, topic=topic, tz=ctx.clock.tz), chat=True):
            return
        if text.strip().lower() in ("напоминания", "мои напоминания"):
            items = await reminders.upcoming(ctx)
            lines = [f"• {reminders.when_text(ctx, due)} — {escape(what)}" for _, due, what in items]
            await ctx.tg.send("\n".join(["⏰ <b>Напоминания</b>", *lines]) if lines else "напоминаний нет",
                              reply_to=message.message_id, **where)
            return
        if reminders.wants_reminder(text) and await reminders.handle(ctx, text, reply_to=message.message_id,
                                                                      **where):
            return
        quoted = message.reply_to_message.text if message.reply_to_message and message.reply_to_message.text \
            and message.reply_to_message.message_id != message.message_thread_id else None
        await assistant.reply(ctx, message.text or "", chat_id=message.chat.id, thread_id=message.message_thread_id,
                              reply_to=message.message_id, quoted=quoted)
        return
    await dispatch_text(ctx, to_incoming(message, topic=topic, tz=ctx.clock.tz))


async def on_edit(message: Message, ctx: AppContext) -> None:
    topic = await resolve_topic(ctx, message)
    if topic in CHAT_ROLES:
        return
    await dispatch_edit(ctx, to_incoming(message, topic=topic, tz=ctx.clock.tz))


async def on_reminder_button(query: CallbackQuery, ctx: AppContext) -> None:
    parts = (query.data or "").split(":")
    message = query.message if isinstance(query.message, Message) else None
    if message is None or len(parts) < 3 or not parts[2].isdigit():
        await query.answer("Устарело")
        return
    rid = int(parts[2])
    if parts[1] == "x":
        what = await reminders.cancel(ctx, rid)
        await query.answer("Отменил" if what else "Уже не актуально")
        if what:
            await ctx.tg.edit(message.message_id, f"<s>⏰ {escape(what)}</s> — отменено", chat_id=message.chat.id)
        return
    if parts[1] == "s" and len(parts) > 3 and parts[3].isdigit():
        due = await reminders.snooze(ctx, rid, int(parts[3]))
        if due is None:
            await query.answer("Устарело")
            return
        when = reminders.when_text(ctx, due)
        await query.answer(f"Напомню {when}")
        await ctx.tg.edit(message.message_id, f"{message.html_text} — отложено на {when}", chat_id=message.chat.id)
        return
    await query.answer()


async def on_chat_action(query: CallbackQuery, ctx: AppContext) -> None:
    """«Да / Нет» under a chat answer that proposed an action (hide classes, remember, a setting)."""
    parts = (query.data or "").split(":")
    message = query.message if isinstance(query.message, Message) else None
    if message is None or len(parts) != 3 or not parts[1].isdigit():
        await query.answer("Устарело")
        return
    result = await chat_actions.resolve(ctx, int(parts[1]), parts[2] == "y")
    await query.answer()
    await ctx.tg.edit(message.message_id, f"{message.html_text}\n{result}", chat_id=message.chat.id)


def build_router() -> Router:
    """Plain text, edits and the reminder/assistant buttons; last in the dispatcher.
    A fresh router per call: an aiogram router can be attached to one dispatcher only."""
    router = Router(name="core-messages")
    router.message.register(topic_service, F.forum_topic_created | F.forum_topic_edited)
    router.message.register(on_text, F.text & ~F.text.startswith("/"))
    router.edited_message.register(on_edit, F.text)
    router.callback_query.register(on_reminder_button, F.data.startswith("rm:"))
    router.callback_query.register(on_chat_action, F.data.startswith("ia:"))
    return router
