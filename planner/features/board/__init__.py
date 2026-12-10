
from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from planner.features.base import Feature, JobSpec, ctx_state
from planner.features.board import service
from planner.settings import SettingSpec, parse_flag

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.bus import ItemEvent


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
                                "в твоей группе — никогда")]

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
