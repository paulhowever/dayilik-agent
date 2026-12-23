"""The aiogram side of a trace (services/trace): which updates get one, what the bot sent, and /why."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from aiogram import BaseMiddleware, Router
from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType
from aiogram.filters import Command
from aiogram.types import Message, TelegramObject

from planner.services import trace, trace_why

if TYPE_CHECKING:
    from aiogram import Bot
    from aiogram.methods import TelegramMethod

    from planner.context import AppContext

log = logging.getLogger(__name__)
NOT_TEXT = "(голосовое или файл)"


def _begun(event: Any, data: dict[str, Any]) -> tuple[trace.Trace, tuple[str, str] | None] | None:
    """The trace this update starts (his message, not a command) or continues (a button under a traced answer)."""
    ctx, user, chat = data.get("ctx"), data.get("event_from_user"), data.get("event_chat")
    if ctx is None or user is None or chat is None or not trace.is_his(ctx, user.id, chat):
        return None
    message, query = getattr(event, "message", None), getattr(event, "callback_query", None)
    if message is not None:
        said = message.text or message.caption
        file = message.voice or message.video_note or message.audio or message.photo or message.document
        if (said or "").startswith("/") or not (said or file):
            return None
        new = trace.started(ctx, chat.id, message.message_id, said or NOT_TEXT)
        return (new, None) if new is not None else None
    if query is None or not isinstance(query.message, Message) or not query.data:
        return None
    old = trace.find(ctx, chat.id, query.message.message_id)
    if old is None:
        return None
    markup = query.message.reply_markup
    label = next((b.text for row in (markup.inline_keyboard if markup else []) for b in row
                  if b.callback_data == query.data), query.data)
    return old, (label, query.data)


class TraceUpdates(BaseMiddleware):
    """Inside the access check: the person's own context is chosen."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        try:
            begun = _begun(event, data)
        except Exception as exc:  # noqa: BLE001 - a trace is never worth his message
            log.warning("a trace was not started: %s", type(exc).__name__)
            begun = None
        if begun is None:
            return await handler(event, data)
        async with trace.following(data["ctx"], begun[0], pressed=begun[1]):
            return await handler(event, data)


class TraceSends(BaseRequestMiddleware):
    async def __call__(self, make_request: NextRequestMiddlewareType, bot: Bot, method: TelegramMethod[Any]) -> Any:
        result = await make_request(bot, method)
        try:
            trace.note_sent(method, result)
        except Exception as exc:  # noqa: BLE001 - the message is already sent
            log.warning("a sent message was not traced: %s", type(exc).__name__)
        return result


async def may_ask(message: Message, ctx: AppContext) -> bool:
    """/why is the owner's, in his own chats: for anyone else there is no such command."""
    return ctx.runs_instance and (message.chat.type == "private" or ctx.owner.in_planner(message.chat.id))


async def why(message: Message, ctx: AppContext) -> None:
    """/why: how the last message was handled; as a reply, the message replied to."""
    asked = message.reply_to_message
    if asked is not None and asked.message_id != message.message_thread_id:  # not the topic's root
        found, missing = trace.find(ctx, message.chat.id, asked.message_id), trace_why.NOT_KEPT
    else:
        kept = trace.kept(ctx)
        found, missing = (kept[-1] if kept else None), trace_why.NOTHING_YET
    await message.reply(trace_why.told(found) if found is not None else missing)


def build_router() -> Router:
    """A router of its own: the core's commands answer everyone, this one does not exist for anyone else."""
    router = Router(name="trace")
    router.message.register(why, Command("why"), may_ask)
    return router
