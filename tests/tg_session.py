"""A Telegram HTTP session that records every method instead of sending it.

Tests that go through the real Bot (BotMessenger, the dispatcher, message.reply in handlers) see exactly what
would reach Telegram after the session middlewares (QuietTopics), so the owner's rules are checked where prod
enforces them.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import TelegramMethod
from aiogram.types import Chat, Message, MessageId, User

BOT_USER = User(id=1, is_bot=True, first_name="planner")


class RecordingSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []
        # method name -> a value, an exception, or a function of the method (an answer per call) for methods without
        # a default
        self.responses: dict[str, Any] = {}
        self._failures: list[tuple[str, BaseException]] = []
        self._next_id = 1000

    def fail_next(self, method: str, exc: BaseException) -> None:
        """The next call of `method` (e.g. "SendMessage") raises exc instead of being recorded."""
        self._failures.append((method, exc))

    async def make_request(
        self, bot: Bot, method: TelegramMethod[Any], timeout: int | None = None  # noqa: ASYNC109 - aiogram's API
    ) -> Any:
        name = type(method).__name__
        for n, (wanted, exc) in enumerate(self._failures):
            if wanted == name:
                del self._failures[n]
                raise exc
        self.calls.append(method)
        if name in self.responses:
            value = self.responses[name]
            if callable(value):
                value = value(method)
            if isinstance(value, BaseException):
                raise value
            return value
        returning = method.__returning__
        if returning is Message:
            self._next_id += 1
            chat_id = getattr(method, "chat_id", 0)
            return Message(message_id=self._next_id, date=datetime(2026, 10, 16, tzinfo=UTC),
                           chat=Chat(id=chat_id if isinstance(chat_id, int) else 0, type="supergroup"),
                           from_user=BOT_USER, message_thread_id=getattr(method, "message_thread_id", None),
                           text=getattr(method, "text", None) or getattr(method, "caption", None))
        if returning is MessageId:
            self._next_id += 1
            return MessageId(message_id=self._next_id)
        if returning is bool:
            return True
        raise NotImplementedError(f"RecordingSession has no answer for {name}: set session.responses[{name!r}]")

    async def stream_content(
        self, url: str, headers: dict[str, Any] | None = None,
        timeout: int = 30,  # noqa: ASYNC109 - aiogram's API
        chunk_size: int = 65536, raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        yield b""

    async def close(self) -> None:
        return None

    # --- views for assertions ---

    def named(self, *names: str) -> list[TelegramMethod[Any]]:
        return [m for m in self.calls if type(m).__name__ in names]

    def sends(self) -> list[TelegramMethod[Any]]:
        """Everything that posts a message into the chat."""
        return [m for m in self.calls if type(m).__name__.startswith(("Send", "Copy", "Forward"))
                and type(m).__name__ != "SendChatAction"]


def recording_bot() -> tuple[Bot, RecordingSession]:
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode

    session = RecordingSession()
    return Bot("123456:TESTtoken", session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML)), session
