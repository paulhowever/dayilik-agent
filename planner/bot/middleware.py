
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from planner.config import Settings

log = logging.getLogger(__name__)


def is_allowed(
    settings: Settings, *, user_id: int | None, chat_id: int | None, chat_type: str | None, text: str | None
) -> bool:
    is_whoami = bool(text) and text.strip().split("@")[0].split(" ")[0] == "/whoami"  # type: ignore[union-attr]
    if settings.setup_mode:
        return is_whoami  # first run: only /whoami so the owner can learn the ids
    if user_id != settings.owner_id:
        return False
    if settings.planner_chat_id is None:
        return is_whoami
    allowed_chats = {settings.planner_chat_id}
    if settings.rhythm_chat_id:
        allowed_chats.add(settings.rhythm_chat_id)
    return chat_id in allowed_chats or chat_type == "private"


class AccessMiddleware(BaseMiddleware):
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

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
        ):
            return await handler(event, data)
        log.debug("update dropped by access control")
        return None
