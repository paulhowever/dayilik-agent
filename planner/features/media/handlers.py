"""aiogram layer of the media feature: thin handlers that convert and call the services."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from planner.bot.convert import resolve_topic, thread_of, to_incoming
from planner.context import AppContext
from planner.features.media import docs
from planner.features.media.files import file_of
from planner.services.actions import ItemNotFound
from planner.topics import IGNORED_ROLES, NO_LLM_ROLES

if TYPE_CHECKING:
    from planner.features.media import MediaFeature

# messages.kind has no audio/video: a record is stored as a doc (only its caption is ever plan text)
MESSAGE_KINDS = {"voice": "voice", "video_note": "video_note", "photo": "photo", "document": "doc", "audio": "doc",
                 "video": "doc", "animation": "doc"}
MEDIA = F.voice | F.video_note | F.audio | F.video | F.photo | F.document


def build_router(feature: MediaFeature) -> Router:
    router = Router(name="feature-media")

    @router.message(Command("doc"))
    async def doc_search(message: Message, command: CommandObject, ctx: AppContext) -> None:
        text = await docs.doc_command(ctx, command.args or "")
        await ctx.tg.send(text, thread_id=thread_of(message), reply_to=message.message_id, chat_id=message.chat.id)

    # A caption starting with "/" is a command for another feature (e.g. "/import" of rhythm): not ours.
    @router.message(MEDIA, ~F.caption.startswith("/"))
    async def on_media(message: Message, ctx: AppContext) -> None:
        file = file_of(message)
        if file is None:
            return
        topic = await resolve_topic(ctx, message)
        incoming = to_incoming(message, topic=topic, tz=ctx.clock.tz, kind=MESSAGE_KINDS[file.kind])
        await feature.handle(ctx, replace(incoming, file_name=file.name), file)

    @router.edited_message(F.caption, F.document | F.photo)
    async def on_caption_edit(message: Message, ctx: AppContext) -> None:
        topic = await resolve_topic(ctx, message)
        if topic in NO_LLM_ROLES and topic not in IGNORED_ROLES:
            await docs.update_tags(ctx, message.chat.id, message.message_id, message.caption)

    @router.callback_query(F.data.startswith("m:"))
    async def on_button(query: CallbackQuery, ctx: AppContext) -> None:
        parts = (query.data or "").split(":", 3)
        action, raw_id = (parts + ["", ""])[1:3]
        arg = parts[3] if len(parts) > 3 else None
        message = query.message if isinstance(query.message, Message) else None
        if message is None or not raw_id.isdigit():
            await query.answer("Сообщение устарело")
            return
        try:
            toast = await feature.button(ctx, action, int(raw_id), chat_id=message.chat.id,
                                         msg_id=message.message_id, arg=arg)
        except ItemNotFound:
            toast = "Пункт не найден"
        await query.answer(toast)

    return router
