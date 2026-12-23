"""The owner's command typed in itmo (his message there is input, as in «бот»); in summary only with
the pinned plan (plan_source pin): with the board summary is not read at all (bot/usage.IgnoredTopics).

Its answer goes to «бот», not to the feed (QuietTopics reads ANSWER_IN_BOT), and once a handler took it, the
message itself is deleted: the plan topics keep the bot's plan post only. A command nobody answers stays where he
typed it, with 🤔, and «Нет такой команды» goes to «бот».
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.types import Message, TelegramObject

from planner.bot.convert import thread_of
from planner.bot.handlers_messages import COMMAND_LIKE, UNKNOWN_COMMAND
from planner.bot.quiet import ANSWER_IN_BOT
from planner.topics import HARD_QUIET

FAILED = "🤔"  # as services/plan_input: the message stays, not understood


class PlanTopicCommands(BaseMiddleware):
    """Inside the access check (it picks the ctx): only the owner's context in his planner group."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        ctx = data.get("ctx")
        message = getattr(event, "message", None)
        if ctx is None or not ctx.forum or not isinstance(message, Message) \
                or not ctx.owner.in_planner(message.chat.id) or not re.match(COMMAND_LIKE, message.text or "") \
                or await ctx.topics.role_for(thread_of(message)) not in HARD_QUIET:
            return await handler(event, data)
        token = ANSWER_IN_BOT.set(True)
        try:
            result = await handler(event, data)
            if result is UNHANDLED:
                await ctx.tg.send(UNKNOWN_COMMAND, thread_id=await ctx.bot_thread())
        finally:
            ANSWER_IN_BOT.reset(token)
        if result is UNHANDLED:
            await ctx.tg.react(message.message_id, FAILED, chat_id=message.chat.id)
        else:
            await ctx.tg.delete(message.message_id, chat_id=message.chat.id)
        return result
