"""Usage metrics for the updates that reach a handler: a command by its name, a button by its prefix.

Runs after AccessMiddleware, so data["ctx"] is already the context of the person who wrote (a guest's event goes
into his own base). Only the name is kept: never the arguments, the callback's ids or the message text."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from planner.bot.convert import thread_of
from planner.services.metrics import word
from planner.topics import IGNORED_ROLES, UNREAD_ROLES


GROUP_COMMANDS = frozenset({"pairs", "dd", "day", "slots", "help"})  # the group feature: the study layer's commands


def command_name(text: str | None) -> str | None:
    """«/dd@bot 5» -> «dd»; None when the text is not a command."""
    if not text or not text.startswith("/"):
        return None
    name = word(text.split(maxsplit=1)[0][1:].split("@")[0])
    return name or None


class IgnoredTopics(BaseMiddleware):

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        ctx = data.get("ctx")
        message = getattr(event, "message", None) or getattr(event, "edited_message", None)
        query = getattr(event, "callback_query", None)
        if message is None and query is not None and isinstance(query.message, Message):
            message = query.message
        if (ctx is not None and isinstance(message, Message) and ctx.owner.in_planner(message.chat.id)
                and await ctx.topics.role_for(thread_of(message)) in IGNORED_ROLES):
            return None
        return await handler(event, data)


class UsageMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        ctx = data.get("ctx")
        if ctx is not None:
            message = getattr(event, "message", None)
            query = getattr(event, "callback_query", None)
            if message is not None and (name := command_name(message.text)) is not None:
                if await self._counts(ctx, message, name):
                    await ctx.metrics.note("command", name)
            elif query is not None and query.data and await self._button_counts(ctx, query.message):
                await ctx.metrics.note("button", query.data.split(":")[0])
        return await handler(event, data)

    @staticmethod
    async def _button_counts(ctx: Any, message: Any) -> bool:
        if message is None:
            return True
        if ctx.group_chat is not None and message.chat.id == ctx.group_chat:
            return False
        if ctx.owner.chat_id is not None and message.chat.id == ctx.owner.chat_id:
            thread = thread_of(message) if isinstance(message, Message) else None
            role = await ctx.topics.role_for(thread)
            return role not in UNREAD_ROLES and role not in IGNORED_ROLES
        return True

    @staticmethod
    async def _counts(ctx: Any, message: Message, name: str) -> bool:
        if ctx.group_chat is not None and message.chat.id == ctx.group_chat:
            return name in GROUP_COMMANDS
        if ctx.owner.chat_id is not None and message.chat.id == ctx.owner.chat_id:
            role = await ctx.topics.role_for(thread_of(message))
            return role not in UNREAD_ROLES and role not in IGNORED_ROLES
        return True
