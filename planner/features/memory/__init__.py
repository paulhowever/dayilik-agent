"""The facts the bot notices about the owner itself: the daily read (extract) and «Не то» under its receipt."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from planner.features.base import Feature, JobSpec
from planner.features.memory import extract
from planner.services.chat import OWN_WORDS
from planner.services.chat_actions import memory
from planner.settings import SettingSpec, parse_flag

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)


async def on_not_this(query: CallbackQuery, ctx: AppContext) -> None:
    """mem:no:<line>:<key>: the fact out of the list (journal) and refused; its line struck, its button gone."""
    _, _, line, key = ((query.data or "") + ":::").split(":", 3)
    key = key.rstrip(":")
    message = query.message
    said = message.text if isinstance(message, Message) and message.text else ""
    text = next((t.removeprefix(f"{line}. ") for t in said.split("\n") if t.startswith(f"{line}. ")), None)
    gone = await memory.refuse(ctx, key, text)
    log.info("memory: «Не то», %d removed", int(gone))
    if isinstance(message, Message) and message.text:
        struck = "\n".join(f"<s>{t}</s>" if t.startswith(f"{line}. ") else t for t in message.html_text.split("\n"))
        rows = message.reply_markup.inline_keyboard if message.reply_markup else []
        left = [row for row in rows if row[0].callback_data != query.data]
        try:
            await ctx.tg.edit(message.message_id, struck, chat_id=message.chat.id,
                              kb=InlineKeyboardMarkup(inline_keyboard=left) if left else None)
        except Exception as exc:  # noqa: BLE001 - deleted, a network error: the fact is gone, the toast says so
            log.warning("memory: the receipt not edited: %s", type(exc).__name__)
    await query.answer("Убрал и больше не предложу" if gone else "Этого уже нет в памяти")


class MemoryFeature(Feature):
    name = "memory"

    @property
    def title(self) -> str:
        return "Память"

    def router(self) -> Router:
        router = Router(name="memory")
        router.callback_query(F.data.startswith("mem:no:"))(on_not_this)
        return router

    def jobs(self) -> list[JobSpec]:
        return [JobSpec("memory.extract", extract.run, schedule=extract.AT)]

    def settings(self) -> list[SettingSpec]:
        return [SettingSpec("memory_extract", False, parse_flag,
                            doc="бот сам замечает факты обо мне — раз в день, квитанция с «Не то» в «бот»")]

    async def on_startup(self, ctx: AppContext) -> None:
        if ctx.runs_instance:
            ctx.extras[OWN_WORDS] = extract.mark_own


feature = MemoryFeature()
