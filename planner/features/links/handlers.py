"""aiogram layer of the links feature: /itmo /subj /subjects /gym /gym_plan /funnel /wishlist and «l:» buttons."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from planner.bot.convert import thread_of
from planner.context import AppContext
from planner.features.links import fam, gym, me, work
from planner.features.schedule import itmo
from planner.services import chat_actions, subjects
from planner.services.actions import ItemNotFound
from planner.services.chat_actions import subjects_fix

HELP = [
    "/itmo — открытое по вузу по предметам и стадиям",
    "/subj яз — один предмет: ближайшая пара и открытое",
    "/subjects — предметы семестра и сокращения; /subjects fix — поправить предметы пунктов",
    "/gym — отсчёт до цели, тренировки недели, «тренировка выполнена»",
    "/gym_plan вт,чт 19:00 — повторяющиеся тренировки до цели",
    "/funnel — воронка вакансий hh.ru",
    "/wishlist — идеи подарков из Маркета",
]


async def button(ctx: AppContext, data: str, *, chat_id: int, thread_id: int | None, msg_id: int) -> str:
    """Apply an «l:» button and return the toast. Free of aiogram types for tests."""
    parts = data.split(":")
    try:
        if len(parts) == 4 and parts[1] == "vac" and parts[2].isdigit():
            return await work.vacancy_action(ctx, int(parts[2]), parts[3], chat_id=chat_id, thread_id=thread_id,
                                             card_msg_id=msg_id)
        if len(parts) == 4 and parts[1] == "me" and parts[3].isdigit():
            return await me.review_action(ctx, parts[2], int(parts[3]), chat_id=chat_id)
        if data == gym.DONE_BUTTON:
            return await gym.mark_done(ctx)
    except ItemNotFound:
        return "Пункт не найден"
    return "Кнопка устарела"


def build_router() -> Router:
    router = Router(name="links")

    @router.callback_query(F.data.startswith("l:"))
    async def on_button(query: CallbackQuery, ctx: AppContext) -> None:
        message = query.message if isinstance(query.message, Message) else None
        if message is None:
            await query.answer("Сообщение устарело")
            return
        toast = await button(ctx, query.data or "", chat_id=message.chat.id, thread_id=thread_of(message),
                             msg_id=message.message_id)
        await query.answer(toast)

    @router.message(Command("itmo"))
    async def itmo_cmd(message: Message, ctx: AppContext) -> None:
        await message.reply(await itmo.overview(ctx))

    @router.message(Command("subj"))
    async def subj_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
        await message.reply(await itmo.subject_view(ctx, command.args or ""))

    @router.message(Command("subjects"))
    async def subjects_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
        if (command.args or "").strip().lower() != "fix":
            await message.reply(await subjects.listing(ctx))
            return
        text, proposed = await subjects_fix.report(ctx)
        await message.reply(text, reply_markup=await chat_actions.propose(ctx, proposed) if proposed else None)

    @router.message(Command("gym"))
    async def gym_cmd(message: Message, ctx: AppContext) -> None:
        text, kb = await gym.overview(ctx)
        await message.reply(text, reply_markup=kb)

    @router.message(Command("gym_plan"))
    async def gym_plan_cmd(message: Message, command: CommandObject, ctx: AppContext) -> None:
        source = (message.chat.id, message.message_id, thread_of(message))
        await message.reply(await gym.create_plan(ctx, command.args or "", source=source))

    @router.message(Command("funnel"))
    async def funnel_cmd(message: Message, ctx: AppContext) -> None:
        await message.reply(await work.funnel_text(ctx))

    @router.message(Command("wishlist"))
    async def wishlist_cmd(message: Message, ctx: AppContext) -> None:
        await message.reply(await fam.wishlist_text(ctx))

    return router
