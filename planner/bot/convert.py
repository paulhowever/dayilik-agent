"""aiogram Message -> IncomingMessage, plus topic learning from forum service data."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from aiogram.types import (
    Message,
    MessageOriginChannel,
    MessageOriginChat,
    MessageOriginHiddenUser,
    MessageOriginUser,
)

from planner.models import IncomingMessage
from planner.text.segment import utf16_ranges_to_py

if TYPE_CHECKING:
    from planner.context import AppContext


def thread_of(message: Message) -> int | None:
    """Forum topic id; None for General (replies there may carry a thread id that is not a topic)."""
    return message.message_thread_id if message.is_topic_message else None


def forward_label(message: Message) -> str | None:
    origin = message.forward_origin
    if origin is None:
        return None
    if isinstance(origin, MessageOriginUser):
        return origin.sender_user.full_name
    if isinstance(origin, MessageOriginHiddenUser):
        return origin.sender_user_name
    if isinstance(origin, MessageOriginChat):
        return origin.sender_chat.title or "чат"
    if isinstance(origin, MessageOriginChannel):
        return origin.chat.title or "канал"
    return "неизвестный источник"


def _aware(value: datetime | int | None, tz) -> datetime | None:
    """aiogram gives `date` as datetime but `edit_date` as a unix timestamp."""
    if value is None:
        return None
    if isinstance(value, int):
        return datetime.fromtimestamp(value, tz)
    return value.astimezone(tz)


def to_incoming(message: Message, *, topic: str | None, tz, text: str | None = None, kind: str | None = None
                ) -> IncomingMessage:  # tz is a ZoneInfo
    body = text if text is not None else (message.text or message.caption or "")
    entities = message.entities if message.text is not None else message.caption_entities
    struck_utf16 = [(e.offset, e.length) for e in (entities or []) if e.type == "strikethrough"]
    forward = forward_label(message)
    return IncomingMessage(
        chat_id=message.chat.id,
        msg_id=message.message_id,
        thread_id=thread_of(message),
        date=_aware(message.date, tz),  # type: ignore[arg-type]
        edited_date=_aware(message.edit_date, tz),
        text=body,
        kind=kind or ("forward" if forward else "text"),
        struck=utf16_ranges_to_py(body, struck_utf16) if text is None else [],
        forward_from=forward,
        topic=topic,
        reply_to_msg_id=_reply_target(message),
    )


def _reply_target(message: Message) -> int | None:
    reply = message.reply_to_message
    if reply is None or reply.forum_topic_created is not None:
        return None  # in a topic every message "replies" to the topic's service message
    return reply.message_id


async def resolve_topic(ctx: AppContext, message: Message) -> str | None:
    """Learn topic names from forum service data, then map the thread to a role. Any chat other than the planner
    group (his private chat with the bot; a person without a planner group has only that one) is «private»: a chat."""
    if message.chat.type == "private" or (ctx.owner.chat_id is not None and message.chat.id != ctx.owner.chat_id):
        return "private"
    thread_id = thread_of(message)
    created = message.forum_topic_created or (
        message.reply_to_message.forum_topic_created if message.reply_to_message else None
    )
    if created is not None and thread_id is not None:
        await ctx.topics.learn(thread_id, created.name)
    if message.forum_topic_edited is not None and message.forum_topic_edited.name and thread_id is not None:
        await ctx.topics.rename(thread_id, message.forum_topic_edited.name)
    return await ctx.topics.role_for(thread_id)


# --- praise clips (sent from the @sounds inline bot into the «бот» topic) ---

SOUND_BOTS = ("sounds",)  # @sounds; clips via other inline audio bots can be added here


def clip_of(message: Message) -> tuple[str, str, str, str] | None:
    """(file_unique_id, file_id, kind, title) of an audio file or of a voice sent via a sounds bot."""
    if message.audio is not None:
        a = message.audio
        title = " — ".join(p for p in (a.performer, a.title) if p) or a.file_name or "звук"
        return a.file_unique_id, a.file_id, "audio", title
    via = (message.via_bot.username or "").lower() if message.via_bot else ""
    if message.voice is not None and via in SOUND_BOTS:
        return message.voice.file_unique_id, message.voice.file_id, "voice", message.caption or "звук"
    return None
