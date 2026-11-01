
from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from planner.bot.convert import thread_of
from planner.features.proactive import routines
from planner.features.proactive.buttons import press
from planner.features.proactive.common import Target
from planner.features.proactive.evening import run_evening
from planner.features.proactive.morning import run_morning
from planner.features.proactive.weekly import run_weekly

if TYPE_CHECKING:
    from planner.context import AppContext


def target_of(message: Message) -> Target:
    return Target(chat_id=message.chat.id, thread_id=thread_of(message), reply_to=message.message_id)


def pressed_on(query: CallbackQuery, ctx: AppContext) -> tuple[int, int | None]:
    """(chat_id, msg_id) of the pressed message; a message too old to read (InaccessibleMessage) still has both."""
    message = query.message
    if message is None:
        return int(ctx.owner.chat_id or 0), None
    return message.chat.id, message.message_id


def build_router() -> Router:
    """A fresh router per call: an aiogram router can be attached to one dispatcher only."""
    router = Router(name="proactive")

    @router.callback_query(F.data.startswith("p:"))
    async def on_button(query: CallbackQuery, ctx: AppContext) -> None:
        chat_id, msg_id = pressed_on(query, ctx)
        toast = await press(ctx, query.data or "", chat_id=chat_id, msg_id=msg_id)
        await query.answer(toast)

    @router.message(Command("today"))
    async def today(message: Message, ctx: AppContext) -> None:
        await run_morning(ctx, target_of(message))

    @router.message(Command("review"))
    async def review(message: Message, ctx: AppContext) -> None:
        await run_evening(ctx, target_of(message))

    @router.message(Command("routines"))
    async def routines_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
        args = (command.args or "").split()
        if len(args) == 2 and args[0] == "rm" and args[1].isdigit():
            await message.reply(await routines.remove(ctx, int(args[1])))
            return
        await message.reply(await routines.listing(ctx))

    @router.message(Command("week"))
    async def week(message: Message, ctx: AppContext) -> None:
        await run_weekly(ctx, target_of(message))

    @router.message(Command("month"))
    async def month(message: Message, ctx: AppContext) -> None:
        from planner.features.proactive.monthly import run_monthly

        args = (message.text or "").split()[1:]
        previous = bool(args and args[0].lower() in ("prev", "прошлый")) or ctx.clock.today().day <= 3
        await run_monthly(ctx, target_of(message), previous=previous)

    return router
