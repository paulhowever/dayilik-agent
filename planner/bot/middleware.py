
from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from datetime import time as dtime
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from planner.config import Settings

log = logging.getLogger(__name__)

THROTTLE = 600.0
GUEST_DAILY = 20
GUEST_SHARE = 0.7
GUEST_LIMIT_TEXT = "…"


def is_allowed(
    settings: Settings, *, user_id: int | None, chat_id: int | None, chat_type: str | None, text: str | None,
    group_open: bool = False,
) -> bool:
    is_whoami = bool(text) and text.strip().split("@")[0].split(" ")[0] == "/whoami"  # type: ignore[union-attr]
    if settings.setup_mode:
        return is_whoami  # first run: only /whoami so the owner can learn the ids
    if settings.group_chat_id is not None and chat_id == settings.group_chat_id:
        # everyone in the groupmates' chat, but only while the group's gate router is mounted to answer there:
        # without it (the feature failed to start) the core handlers would serve the owner's plan to them
        return group_open
    if user_id != settings.owner_id:
        return False
    if settings.planner_chat_id is None or is_whoami:
        return is_whoami  # /whoami anywhere: the owner learns a new chat's id (the groupmates' chat)
    allowed_chats = {settings.planner_chat_id}
    return chat_id in allowed_chats or chat_type == "private"


class AccessMiddleware(BaseMiddleware):
    def __init__(self, settings: Settings, *, group_open: bool = False) -> None:
        self.settings = settings
        self.group_open = group_open  # the group feature's gate router takes the groupmates' chat
        self._refused: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        message = getattr(event, "message", None) or getattr(event, "edited_message", None)
        text = getattr(message, "text", None) if message is not None else None
        if is_allowed(
            self.settings,
            user_id=user.id if user else None,
            chat_id=chat.id if chat else None,
            chat_type=chat.type if chat else None,
            text=text,
            group_open=self.group_open,
        ):
            return await handler(event, data)
        if message is not None and chat is not None and chat.type == "private" and user is not None \
                and not self.settings.setup_mode:
            if getattr(event, "edited_message", None) is None:
                await self._outsider(message, user.id, data.get("ctx"))
            return None
        log.debug("update dropped by access control")
        return None

    async def _outsider(self, message: Any, user_id: int, ctx: Any) -> None:
        from planner.services import assistant

        if ctx is None:
            return
        text = (message.text or "").strip()
        if user_id in self.settings.guest_ids:
            if text and not text.startswith("/"):
                if not await self._guest_may_ask(ctx, message.chat.id):
                    await ctx.tg.send(GUEST_LIMIT_TEXT, chat_id=message.chat.id, reply_to=message.message_id)
                    return
                await assistant.reply(ctx, text, chat_id=message.chat.id, thread_id=None,
                                      reply_to=message.message_id, guest=True)
            elif text.startswith("/"):
                await ctx.tg.send("…", chat_id=message.chat.id)
            return
        now = time.monotonic()
        if now - self._refused.get(user_id, -THROTTLE) < THROTTLE:
            return
        self._refused[user_id] = now
        log.info("refused a private message from a stranger")
        await ctx.tg.send(assistant.refusal(), chat_id=message.chat.id)

    async def _guest_may_ask(self, ctx: Any, chat_id: int) -> bool:
        if await ctx.llm.paid_calls_today() >= GUEST_SHARE * self.settings.paid_daily_limit:
            log.info("guest refused: %d%% of the paid limit is used", int(GUEST_SHARE * 100))
            return False
        midnight = datetime.combine(ctx.clock.today(), dtime(), tzinfo=ctx.clock.tz)
        asked = await ctx.db.fetchval(
            "SELECT COUNT(*) FROM assistant_turns WHERE chat_id = ? AND role = 'user' AND created_at >= ?",
            (chat_id, midnight.isoformat()),
        )
        return int(asked or 0) < GUEST_DAILY



class InFlightMiddleware(BaseMiddleware):
    """Registers each update's handling, so a deploy waits for a message being parsed instead of cutting it."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        ctx = data.get("ctx")
        if ctx is None:
            return await handler(event, data)
        return await ctx.inflight.run(handler(event, data))
