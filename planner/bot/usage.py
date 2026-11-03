"""Usage metrics for the updates that reach a handler: a command by its name, a button by its prefix.

Runs after AccessMiddleware, so data["ctx"] is already the context of the person who wrote (a guest's event goes
into his own base). Only the name is kept: never the arguments, the callback's ids or the message text."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject


def command_name(text: str | None) -> str | None:
    """«/dd@bot 5» -> «dd»; None when the text is not a command."""
    if not text or not text.startswith("/"):
        return None
    return text.split(maxsplit=1)[0][1:].split("@")[0] or None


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
            if (name := command_name(getattr(message, "text", None))) is not None:
                await ctx.metrics.note("command", name)
            elif query is not None and query.data:
                await ctx.metrics.note("button", query.data.split(":")[0])
        return await handler(event, data)
