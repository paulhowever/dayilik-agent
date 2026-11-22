"""aiogram layer of the media feature: thin handlers that convert and call the services."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.types import CallbackQuery, Message

from planner.bot.convert import resolve_topic, to_incoming
from planner.context import AppContext
from planner.features.media.files import file_of
from planner.services.actions import ItemNotFound

if TYPE_CHECKING:
    from planner.features.media import MediaFeature

# messages.kind has no audio/video: a record is stored as a doc (only its caption is ever plan text)
MESSAGE_KINDS = {"voice": "voice", "video_note": "video_note", "photo": "photo", "document": "doc", "audio": "doc",
                 "video": "doc", "animation": "doc"}
MEDIA = F.voice | F.video_note | F.audio | F.video | F.photo | F.document


def build_router(feature: MediaFeature) -> Router:
    router = Router(name="feature-media")

    async def takes(message: Message, ctx: AppContext) -> bool:
        """Another person's media this feature reads (his photos, PDFs, xlsx); the rest goes on to the core's
        on_guest_media (async: a sync filter would run in a thread)."""
        file = file_of(message)
        return ctx.runs_instance or (file is not None and feature.takes_from_guest(file))

    # A caption starting with "/" is a command for another feature (e.g. "/import" of rhythm): not ours.
    @router.message(MEDIA, ~F.caption.startswith("/"), takes)
    async def on_media(message: Message, ctx: AppContext) -> None:
        file = file_of(message)
        if file is None:
            return
        topic = await resolve_topic(ctx, message)
        incoming = replace(to_incoming(message, topic=topic, tz=ctx.clock.tz, kind=MESSAGE_KINDS[file.kind]),
                           file_name=file.name)
        if message.media_group_id:  # an album: its parts are handled together once they have all arrived
            feature.albums(ctx).add((message.chat.id, message.media_group_id), (incoming, file),
                               lambda parts: feature.handle_album(ctx, parts))
            return
        await feature.handle(ctx, incoming, file)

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
