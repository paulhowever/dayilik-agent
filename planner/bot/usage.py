"""Usage metrics for the updates that reach a handler: a command by its name, a button by its prefix.

Runs after AccessMiddleware, so data["ctx"] is already the context of the person who wrote (a guest's event goes
into his own base). Only the name is kept: never the arguments, the callback's ids or the message text."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import Message, TelegramObject

from planner.bot.convert import thread_of
from planner.services import plan_input
from planner.services.metrics import word
from planner.topics import IGNORED_ROLES, UNREAD_ROLES


GROUP_COMMANDS = frozenset({"pairs", "dd", "day", "slots", "help"})  # the group feature: the study layer's commands


def command_name(text: str | None) -> str | None:
    """«/dd@bot 5» -> «dd»; None when the text is not a command."""
    if not text or not text.startswith("/"):
        return None
    name = word(text.split(maxsplit=1)[0][1:].split("@")[0])
    return name or None


SILENT_ROLES = frozenset(IGNORED_ROLES) | UNREAD_ROLES  # topics no handler ever hears from


def _topic_service(message: Message) -> bool:
    """A topic created or renamed: the one update from such a topic still let through, so the name is learned."""
    return message.forum_topic_created is not None or message.forum_topic_edited is not None


class IgnoredTopics(BaseMiddleware):
    """An update from a topic of the planner group the bot ignores entirely (docs and the like, IGNORED_ROLES) or
    does not read (it, work, me, gym, fam: UNREAD_ROLES; summary while the plan is the board's — he only reads it)
    reaches no handler: no answer, no count, nothing stored, a command, a caption and a press under a card
    there included. Only a topic's creation or rename passes (the topics table learns its name). Inside the access
    check, which picks the ctx."""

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
                and not _topic_service(message)):
            role = await ctx.topics.role_for(thread_of(message))
            if role in SILENT_ROLES or (role == "summary" and await plan_input.board(ctx)):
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
                if self._counts(ctx, message, name):
                    await ctx.metrics.note("command", name)
            elif query is not None and query.data and self._button_counts(ctx, query.message):
                await ctx.metrics.note("button", query.data.split(":")[0])
        return await handler(event, data)

    @staticmethod
    def _button_counts(ctx: Any, message: Any) -> bool:
        """A press under a message in a place the bot reads: never in the groupmates' chat (a groupmate's press is
        not his usage). A topic the bot ignores or does not read never gets here (IgnoredTopics)."""
        return message is None or ctx.group_chat is None or message.chat.id != ctx.group_chat

    @staticmethod
    def _counts(ctx: Any, message: Message, name: str) -> bool:
        """In the groupmates' chat only the study commands (what a groupmate types there is nobody's usage but his
        noise). A topic the bot ignores or does not read never gets here (IgnoredTopics)."""
        if ctx.group_chat is not None and message.chat.id == ctx.group_chat:
            return name in GROUP_COMMANDS
        return True
