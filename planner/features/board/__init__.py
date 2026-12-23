"""The bot's two live plan messages, one in summary and one in itmo, edited in place.

The only posts of the bot in those topics (topics.plan_post lets exactly these through QuietTopics). In the owner's
group it never pins them: he pins them himself. A guest's own group gets the same two, pinned by the bot once; a
private chat (a guest, a solo owner) gets one message of three days instead, pinned once (bot_pins).
Refreshed seconds after item changes (service.DEBOUNCE), at 00:05 (today and
tomorrow move on) and after a deploy; an unchanged text is not edited.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from planner.features.base import Feature, JobSpec, ctx_state
from planner.features.board import service
from planner.settings import SettingSpec, int_in, parse_flag

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.bus import ItemEvent


log = logging.getLogger(__name__)
PIN_DAYS = int_in(1, 7, "нужно число дней от 1 до 7")  # one rule object: settings() is asked more than once


class BoardFeature(Feature):
    name = "board"

    def __init__(self, delay: float | None = service.DEBOUNCE) -> None:
        """delay: the debounce after an item change in seconds; None = only on flush (tests)."""
        self.delay = delay

    def board(self, ctx: AppContext) -> service.Board:
        """This context's board: its dirty flag, debounce task and lock (never shared between contexts)."""
        return ctx_state(ctx, "board", lambda: service.Board(self.delay))

    def settings(self) -> list[SettingSpec]:
        return [SettingSpec("plan_board", True, parse_flag,
                            doc="живые сообщения плана в summary и itmo: бот правит их сам, закрепляешь ты"),
                SettingSpec("bot_pins", True, parse_flag,
                            doc="бот сам закрепляет своё сообщение плана в личке и в группе гостя; "
                                "в твоей группе — никогда", screen="time"),
                # the private chat's window: today and the next days, a guest's own stepper
                SettingSpec("plan_pin_days", service.WINDOW, PIN_DAYS,
                            doc="сколько дней в сообщении плана в личке, от 1 до 7", screen="time")]

    def jobs(self) -> list[JobSpec]:
        return [JobSpec("board.daily", self.refresh_job, schedule="00:05", after_start=self.refresh_job)]

    def help(self) -> list[str]:
        return ["/board — обновить сообщения плана (удалённое пришлю заново)"]

    def router(self) -> Router:
        router = Router(name="board")

        @router.message(Command("board"))
        async def board(message: Message, ctx: AppContext) -> None:
            if not await ctx.kv.get("plan_board"):
                await message.reply("🗂 Сообщения плана выключены: /settings plan_board on")
                return
            await self.board(ctx).refresh(ctx, force=True)
            await message.reply("🗂 Обновил сообщения плана в summary и itmo" if ctx.runs_instance
                                else "🗂 Обновил сообщение плана")

        return router

    async def on_startup(self, ctx: AppContext) -> None:
        for key in ("plan_source", "plan_board"):  # /settings warns when the plan is shown nowhere
            ctx.setting_hooks.setdefault(key, []).append(service.nowhere_warning)

        async def follow(ctx: AppContext) -> None:
            """bot_pins or plan_pin_days changed (the Mini App, /settings): the plan message follows now, not at
            the next change of his deeds; pins off also unpins what the bot pinned in his group."""
            try:  # the value is saved and journaled already: a refused Telegram call must not fail the save
                if not await service.pins(ctx):
                    await service.unpin_group(ctx)
                await self.board(ctx).refresh(ctx)
            except Exception:
                log.warning("board: the plan message did not follow the setting", exc_info=True)

        for key in ("bot_pins", "plan_pin_days"):
            ctx.setting_hooks.setdefault(key, []).append(follow)

    async def on_shutdown(self, ctx: AppContext) -> None:
        self.board(ctx).cancel()

    async def on_item_event(self, ctx: AppContext, event: ItemEvent) -> None:
        if service.affects(event):
            self.board(ctx).touch(ctx)

    async def refresh_job(self, ctx: AppContext) -> None:
        await self.board(ctx).refresh(ctx)

    async def flush(self, ctx: AppContext) -> None:
        """Run a pending refresh now (tests; the bot relies on the debounce task)."""
        await self.board(ctx).flush(ctx)


feature = BoardFeature()

__all__ = ["BoardFeature", "feature"]
