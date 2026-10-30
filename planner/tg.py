
from __future__ import annotations

from typing import Protocol

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    BufferedInputFile,
    ForceReply,
    InlineKeyboardMarkup,
    Message,
    ReactionTypeEmoji,
    ReplyParameters,
)

Markup = InlineKeyboardMarkup | ForceReply | None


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
        self, photo: bytes, *, caption: str = "", thread_id: int | None = None, chat_id: int | None = None
    ) -> int: ...

    async def send_clip(self, kind: str, file_id: str, *, thread_id: int | None = None,
                        chat_id: int | None = None) -> int: ...

    async def sticker_set(self, name: str) -> list[str]: ...

    async def send_sticker(self, file_id: str, *, thread_id: int | None = None, chat_id: int | None = None) -> int: ...

    async def copy(
        self, from_chat_id: int, msg_id: int, *, thread_id: int | None = None, chat_id: int | None = None
    ) -> int: ...

    async def pin(self, msg_id: int, *, chat_id: int | None = None) -> None: ...

    async def react(self, msg_id: int, emoji: str, *, chat_id: int | None = None) -> None: ...

    async def get_pinned(self, *, chat_id: int | None = None) -> Message | None: ...

    async def delete(self, msg_id: int, *, chat_id: int | None = None) -> None: ...

    async def download(self, file_id: str) -> bytes: ...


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
        msg = await self.bot.send_message(
            chat_id=self._chat(chat_id),
            text=text,
            message_thread_id=thread_id,
            reply_markup=kb,
            reply_parameters=ReplyParameters(message_id=reply_to, allow_sending_without_reply=True)
            if reply_to
            else None,
        )
        return msg.message_id

    async def send_photo(
        self, photo: bytes, *, caption: str = "", thread_id: int | None = None, chat_id: int | None = None
    ) -> int:
        msg = await self.bot.send_photo(
            chat_id=self._chat(chat_id), photo=BufferedInputFile(photo, filename="month.png"), caption=caption or None,
            message_thread_id=thread_id,
        )
        return msg.message_id

    async def send_clip(self, kind: str, file_id: str, *, thread_id: int | None = None,
                        chat_id: int | None = None) -> int:
        """Re-send a stored audio or voice by its file id (quietly: a sound, not an alarm)."""
        send = self.bot.send_voice if kind == "voice" else self.bot.send_audio
        msg = await send(self._chat(chat_id), file_id, message_thread_id=thread_id, disable_notification=True)
        return msg.message_id

    async def sticker_set(self, name: str) -> list[str]:
        """File ids of a public sticker pack (any bot may read any public set)."""
        found = await self.bot.get_sticker_set(name=name)
        return [s.file_id for s in found.stickers]

    async def send_sticker(self, file_id: str, *, thread_id: int | None = None, chat_id: int | None = None) -> int:
        msg = await self.bot.send_sticker(self._chat(chat_id), file_id, message_thread_id=thread_id,
                                          disable_notification=True)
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
        result = await self.bot.copy_message(
            chat_id=self._chat(chat_id), from_chat_id=from_chat_id, message_id=msg_id, message_thread_id=thread_id
        )
        return result.message_id

    async def pin(self, msg_id: int, *, chat_id: int | None = None) -> None:
        await self.bot.pin_chat_message(chat_id=self._chat(chat_id), message_id=msg_id, disable_notification=True)

    async def react(self, msg_id: int, emoji: str, *, chat_id: int | None = None) -> None:
        """Quiet acknowledgement instead of a message; chats with reactions disabled are ignored."""
        try:
            await self.bot.set_message_reaction(
                chat_id=self._chat(chat_id), message_id=msg_id, reaction=[ReactionTypeEmoji(emoji=emoji)]
            )
        except TelegramBadRequest:
            pass

    async def get_pinned(self, *, chat_id: int | None = None) -> Message | None:
        """The chat's most recent pinned message (the owner's plan in summary)."""
        chat = await self.bot.get_chat(self._chat(chat_id))
        return chat.pinned_message

    async def delete(self, msg_id: int, *, chat_id: int | None = None) -> None:
        try:
            await self.bot.delete_message(chat_id=self._chat(chat_id), message_id=msg_id)
        except TelegramBadRequest:
            pass

    async def download(self, file_id: str) -> bytes:
        file = await self.bot.get_file(file_id)
        if file.file_path is None:
            raise RuntimeError("Telegram returned no file path (file over 20 MB?)")
        buffer = await self.bot.download_file(file.file_path)
        if buffer is None:
            raise RuntimeError("download failed")
        return buffer.read()
