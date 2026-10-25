
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from planner.bot.convert import thread_of
from planner.context import AppContext
from planner.features.schedule import service


def build_router() -> Router:
    router = Router(name="schedule")

    @router.message(Command("classes"))
    async def classes_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
        if (command.args or "").strip() == "ask":
            if await service.ask(ctx, thread_id=thread_of(message), direct=True) is None:
                await message.reply("…")
            return
        await message.reply(await service.overview(ctx))

    @router.callback_query(F.data.startswith("s:"))
    async def on_button(query: CallbackQuery, ctx: AppContext) -> None:
        if not isinstance(query.message, Message):
            await query.answer()
            return
        parts = (query.data or "").split(":", 2)
        msg_id = query.message.message_id
        if parts[1] == "t" and len(parts) == 3:
            toast = await service.toggle(ctx, msg_id, parts[2])
        else:
            toast = await service.finish(ctx, msg_id, none=parts[1] == "none")
        await query.answer(toast)

    return router
