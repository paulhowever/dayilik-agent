"""Plain text messages and their edits. Media handlers live in the media feature."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.types import Message

from planner.bot.convert import resolve_topic, to_incoming
from planner.context import AppContext
from planner.services import assistant
from planner.services.dispatch import dispatch_edit, dispatch_text

router = Router(name="core-messages")


@router.message(F.forum_topic_created | F.forum_topic_edited)
async def topic_service(message: Message, ctx: AppContext) -> None:
    await resolve_topic(ctx, message)


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, ctx: AppContext) -> None:
    topic = await resolve_topic(ctx, message)
    if topic == "bot":
        quoted = message.reply_to_message.text if message.reply_to_message and message.reply_to_message.text \
            and message.reply_to_message.message_id != message.message_thread_id else None
        await assistant.reply(ctx, message.text or "", chat_id=message.chat.id, thread_id=message.message_thread_id,
                              reply_to=message.message_id, quoted=quoted)
        return
    await dispatch_text(ctx, to_incoming(message, topic=topic, tz=ctx.clock.tz))


@router.edited_message(F.text)
async def on_edit(message: Message, ctx: AppContext) -> None:
    topic = await resolve_topic(ctx, message)
    if topic == "bot":
        return
    await dispatch_edit(ctx, to_incoming(message, topic=topic, tz=ctx.clock.tz))
