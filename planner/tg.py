"""Telegram port: the few bot operations services need, and the aiogram-backed implementation.

Services see plain DTOs (ids, IncomingMessage, PinnedMessage), with one deliberate exception: keyboards are
aiogram's InlineKeyboardMarkup / ForceReply, used as plain data (a pydantic model the services build and the
outbox stores as JSON), never as a handle to the Bot.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol, TypeVar

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BufferedInputFile,
    ForceReply,
    InlineKeyboardMarkup,
    Message,
    ReactionTypeEmoji,
    ReplyParameters,
)

from planner.models import IncomingMessage

log = logging.getLogger(__name__)

T = TypeVar("T")
Markup = InlineKeyboardMarkup | ForceReply | None

# --- the pace of the sends: one per process, whatever context sends -------------

RATE = 25.0  # sends a second on average; Telegram lets a bot about 30
BURST = 3.0  # this many may go without waiting after a quiet spell; RATE + BURST stays under 30
MAX_RETRY_AFTER = 60  # seconds: a longer 429 is raised at once (a proactive message waits in the outbox instead of
# holding its job; under lifecycle.GRACE, so a deploy waits for it too)

_background: ContextVar[bool] = ContextVar("telegram_background", default=False)


@contextmanager
def background() -> Iterator[None]:
    """What is sent inside is the bot's own doing (a scheduled job): an answer to a person goes before it."""
    token = _background.set(True)
    try:
        yield
    finally:
        _background.reset(token)


class Pace:
    """A token bucket with two lines: the answers first, then the scheduled messages, each in its order. No lock and no
    task of its own: everyone waiting sleeps until his turn can come and looks again, so one cancelled just leaves."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.clock, self.sleep = clock, sleep
        self.tokens = BURST
        self.at = clock()
        self.waiting: set[tuple[bool, int]] = set()
        self._numbers = itertools.count()

    def _wait(self, ahead: int) -> float:
        now = self.clock()
        self.tokens, self.at = min(BURST, self.tokens + (now - self.at) * RATE), now
        return (ahead + 1 - self.tokens) / RATE

    async def turn(self) -> None:
        me = (_background.get(), next(self._numbers))
        self.waiting.add(me)
        try:
            while (wait := self._wait(sum(other < me for other in self.waiting))) > 1e-6:
                await self.sleep(wait)
            self.tokens -= 1
        finally:
            self.waiting.discard(me)


PACE = Pace()


async def paced(call: Callable[[], Awaitable[T]]) -> T:
    """One send in its turn; a 429 is waited out as long as Telegram asks and the send repeated once."""
    await PACE.turn()
    try:
        return await call()
    except TelegramRetryAfter as exc:
        if exc.retry_after > MAX_RETRY_AFTER:
            raise
        log.warning("Telegram 429: one more try in %s s", exc.retry_after)
        await PACE.sleep(exc.retry_after)
    await PACE.turn()
    return await call()


@dataclass(frozen=True)
class PinnedMessage:
    """The chat's pinned message: who wrote it and the message itself (UTC dates, topic not resolved)."""

    author_id: int | None
    message: IncomingMessage


def pinned_from(message: Message) -> PinnedMessage:
    from datetime import UTC

    from planner.bot.convert import to_incoming

    return PinnedMessage(message.from_user.id if message.from_user else None,
                         to_incoming(message, topic=None, tz=UTC))


class Messenger(Protocol):
    chat_id: int | None

    async def send(
        self, text: str, *, thread_id: int | None = None, kb: Markup = None, reply_to: int | None = None,
        chat_id: int | None = None,
    ) -> int: ...

    async def edit(
        self, msg_id: int, text: str, *, kb: InlineKeyboardMarkup | None = None, chat_id: int | None = None
    ) -> None: ...

    async def send_photo(
        self, photo: bytes, *, caption: str = "", thread_id: int | None = None, chat_id: int | None = None,
        kb: Markup = None, filename: str = "month.png",
    ) -> int: ...

    async def send_animation(
        self, animation: bytes, *, caption: str = "", thread_id: int | None = None, chat_id: int | None = None,
        kb: Markup = None, filename: str = "animation.mp4",
    ) -> int: ...

    async def send_clip(self, kind: str, file_id: str, *, thread_id: int | None = None,
                        chat_id: int | None = None) -> int: ...

    async def send_document(
        self, data: bytes, filename: str, *, caption: str = "", thread_id: int | None = None,
        reply_to: int | None = None, chat_id: int | None = None,
    ) -> int: ...

    async def sticker_set(self, name: str) -> list[str]: ...

    async def send_sticker(self, file_id: str, *, thread_id: int | None = None, chat_id: int | None = None) -> int: ...

    async def copy(
        self, from_chat_id: int, msg_id: int, *, thread_id: int | None = None, chat_id: int | None = None
    ) -> int: ...

    async def react(self, msg_id: int, emoji: str, *, chat_id: int | None = None) -> None: ...

    async def get_pinned(self, *, chat_id: int | None = None) -> PinnedMessage | None: ...

    async def delete(self, msg_id: int, *, chat_id: int | None = None) -> None: ...

    async def pin(self, msg_id: int, *, chat_id: int | None = None) -> bool: ...

    async def unpin(self, msg_id: int, *, chat_id: int | None = None) -> None: ...

    async def download(self, file_id: str) -> bytes: ...

    async def set_commands(self, commands: list[tuple[str, str]], *, chat_id: int) -> None: ...


class BotMessenger:
    def __init__(self, bot: Bot, chat_id: int | None) -> None:
        self.bot = bot
        self.chat_id = chat_id

    def _chat(self, chat_id: int | None) -> int:
        target = chat_id or self.chat_id
        if target is None:
            raise RuntimeError("PLANNER_CHAT_ID is not configured")
        return target

    async def send(
        self, text: str, *, thread_id: int | None = None, kb: Markup = None, reply_to: int | None = None,
        chat_id: int | None = None,
    ) -> int:
        msg = await paced(lambda: self.bot.send_message(
            chat_id=self._chat(chat_id),
            text=text,
            message_thread_id=thread_id,
            reply_markup=kb,
            reply_parameters=ReplyParameters(message_id=reply_to, allow_sending_without_reply=True)
            if reply_to
            else None,
        ))
        return msg.message_id

    async def send_silent(self, text: str, *, thread_id: int | None = None, chat_id: int | None = None) -> int:
        """send without a sound (disable_notification): a line he reads when he looks, not a ping."""
        msg = await paced(lambda: self.bot.send_message(
            chat_id=self._chat(chat_id), text=text, message_thread_id=thread_id, disable_notification=True))
        return msg.message_id

    async def send_photo(
        self, photo: bytes, *, caption: str = "", thread_id: int | None = None, chat_id: int | None = None,
        kb: Markup = None, filename: str = "month.png",
    ) -> int:
        msg = await paced(lambda: self.bot.send_photo(
            chat_id=self._chat(chat_id), photo=BufferedInputFile(photo, filename=filename), caption=caption or None,
            message_thread_id=thread_id, reply_markup=kb,
        ))
        return msg.message_id

    async def send_animation(
        self, animation: bytes, *, caption: str = "", thread_id: int | None = None, chat_id: int | None = None,
        kb: Markup = None, filename: str = "animation.mp4",
    ) -> int:
        msg = await paced(lambda: self.bot.send_animation(
            chat_id=self._chat(chat_id), animation=BufferedInputFile(animation, filename=filename),
            caption=caption or None, message_thread_id=thread_id, reply_markup=kb,
        ))
        return msg.message_id

    async def send_document(
        self, data: bytes, filename: str, *, caption: str = "", thread_id: int | None = None,
        reply_to: int | None = None, chat_id: int | None = None,
    ) -> int:
        msg = await paced(lambda: self.bot.send_document(
            chat_id=self._chat(chat_id), document=BufferedInputFile(data, filename=filename), caption=caption or None,
            message_thread_id=thread_id,
            reply_parameters=ReplyParameters(message_id=reply_to, allow_sending_without_reply=True)
            if reply_to
            else None,
        ))
        return msg.message_id

    async def send_clip(self, kind: str, file_id: str, *, thread_id: int | None = None,
                        chat_id: int | None = None) -> int:
        """Re-send a stored audio or voice by its file id (quietly: a sound, not an alarm)."""
        send = self.bot.send_voice if kind == "voice" else self.bot.send_audio
        msg = await paced(lambda: send(self._chat(chat_id), file_id, message_thread_id=thread_id,
                                       disable_notification=True))
        return msg.message_id

    async def sticker_set(self, name: str) -> list[str]:
        """File ids of a public sticker pack (any bot may read any public set)."""
        found = await self.bot.get_sticker_set(name=name)
        return [s.file_id for s in found.stickers]

    async def send_sticker(self, file_id: str, *, thread_id: int | None = None, chat_id: int | None = None) -> int:
        msg = await paced(lambda: self.bot.send_sticker(self._chat(chat_id), file_id, message_thread_id=thread_id,
                                                        disable_notification=True))
        return msg.message_id

    async def edit(
        self, msg_id: int, text: str, *, kb: InlineKeyboardMarkup | None = None, chat_id: int | None = None
    ) -> None:
        try:
            await self.bot.edit_message_text(text=text, chat_id=self._chat(chat_id), message_id=msg_id, reply_markup=kb)
        except TelegramBadRequest as exc:
            reason = str(exc).lower()
            if "not modified" in reason:
                return
            if "not found" in reason or "can't be edited" in reason:
                raise LookupError(f"message {msg_id} can no longer be edited") from exc
            raise

    async def copy(
        self, from_chat_id: int, msg_id: int, *, thread_id: int | None = None, chat_id: int | None = None
    ) -> int:
        result = await paced(lambda: self.bot.copy_message(
            chat_id=self._chat(chat_id), from_chat_id=from_chat_id, message_id=msg_id, message_thread_id=thread_id
        ))
        return result.message_id

    async def react(self, msg_id: int, emoji: str, *, chat_id: int | None = None) -> None:
        """Quiet acknowledgement instead of a message; chats with reactions disabled are ignored."""
        try:
            await self.bot.set_message_reaction(
                chat_id=self._chat(chat_id), message_id=msg_id, reaction=[ReactionTypeEmoji(emoji=emoji)]
            )
        except TelegramBadRequest:
            pass

    async def get_pinned(self, *, chat_id: int | None = None) -> PinnedMessage | None:
        """The chat's most recent pinned message (the owner's plan in summary)."""
        chat = await self.bot.get_chat(self._chat(chat_id))
        return pinned_from(chat.pinned_message) if chat.pinned_message is not None else None

    async def delete(self, msg_id: int, *, chat_id: int | None = None) -> None:
        try:
            await self.bot.delete_message(chat_id=self._chat(chat_id), message_id=msg_id)
        except TelegramBadRequest:
            pass

    async def pin(self, msg_id: int, *, chat_id: int | None = None) -> bool:
        """Pin quietly; False when Telegram refused (no right, the message gone): the message lives unpinned."""
        try:
            return await self.bot.pin_chat_message(chat_id=self._chat(chat_id), message_id=msg_id,
                                                   disable_notification=True)
        except TelegramAPIError as exc:
            log.info("pin refused: %s", type(exc).__name__)
            return False

    async def unpin(self, msg_id: int, *, chat_id: int | None = None) -> None:
        try:
            await self.bot.unpin_chat_message(chat_id=self._chat(chat_id), message_id=msg_id)
        except TelegramAPIError as exc:
            log.info("unpin refused: %s", type(exc).__name__)

    async def set_commands(self, commands: list[tuple[str, str]], *, chat_id: int) -> None:
        """The «/» menu of one chat: (command, description) pairs, only there (the owner's chats keep theirs)."""
        await self.bot.set_my_commands([BotCommand(command=c, description=d) for c, d in commands],
                                       scope=BotCommandScopeChat(chat_id=chat_id))

    async def download(self, file_id: str) -> bytes:
        file = await self.bot.get_file(file_id)
        if file.file_path is None:
            raise RuntimeError("Telegram returned no file path (file over 20 MB?)")
        buffer = await self.bot.download_file(file.file_path)
        if buffer is None:
            raise RuntimeError("download failed")
        return buffer.read()


async def send_silently(tg: Messenger, text: str, *, thread_id: int | None = None, chat_id: int | None = None) -> int:
    """Without a sound where the port can (BotMessenger.send_silent); any other port (the tests' fake) sends it
    plainly. Not a Messenger method: one caller (services/changes.py) does not justify a new port method."""
    if isinstance(tg, BotMessenger):
        return await tg.send_silent(text, thread_id=thread_id, chat_id=chat_id)
    return await tg.send(text, thread_id=thread_id, chat_id=chat_id)


async def set_profile(bot: Bot, description: str, short: str) -> list[str]:
    """The bot's description (the empty chat before /start) and short description (its profile page, a link's
    preview): set at start, each only when Telegram has another text, so a restart costs two reads and no write.
    Returns the fields it set."""
    changed: list[str] = []
    if (await bot.get_my_description()).description != description:
        await bot.set_my_description(description=description)
        changed.append("description")
    if (await bot.get_my_short_description()).short_description != short:
        await bot.set_my_short_description(short_description=short)
        changed.append("short_description")
    return changed
