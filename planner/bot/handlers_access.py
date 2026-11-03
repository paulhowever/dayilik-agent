
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from planner.services.access import BLOCKED_HEAD, FORGET_ASK, FORGETTING, USERS_HEAD, kb

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

CARD_ACTIONS = ("ok", "no", "ban", "full")


async def _main(_event: object, ctx: AppContext) -> bool:
    return ctx.is_main and ctx.access is not None


async def _person(_event: object, ctx: AppContext) -> bool:
    return not ctx.is_main and ctx.access is not None


def _target(data: str) -> tuple[str, int] | None:
    parts = data.split(":")
    if len(parts) != 3 or not parts[2].lstrip("-").isdigit():
        return None
    return parts[1], int(parts[2])


def build_router() -> Router:
    owner = Router(name="access-owner")
    owner.message.filter(_main)
    owner.callback_query.filter(_main)

    @owner.message(Command("users"))
    async def users(message: Message, ctx: AppContext) -> None:
        assert ctx.access is not None
        text, markup = await ctx.access.users_view()
        await message.reply(text, reply_markup=markup)

    @owner.callback_query(F.data.startswith("acc:"))
    async def owner_button(cb: CallbackQuery, ctx: AppContext) -> None:
        access = ctx.access
        assert access is not None
        target = _target(cb.data or "")
        if target is None or not ctx.owner.is_owner(cb.from_user.id):
            await cb.answer()
            return
        action, uid = target
        msg = cb.message if isinstance(cb.message, Message) else None
        if action in CARD_ACTIONS:
            line, answer = await access.decide(uid, action)
            if line and msg is not None:
                if (msg.text or "").startswith(USERS_HEAD):  # pressed in /users: the list follows the decision
                    text, markup = await access.users_view()
                    await msg.edit_text(text, reply_markup=markup)
                else:
                    await msg.edit_text(f"{msg.html_text}\n{line}", reply_markup=None)
            await cb.answer(answer)
            return
        if action == "wp":  # an irreversible deletion: one more «Да»
            await cb.answer()
            await ctx.tg.send(f"Стереть данные {uid} сразу, без 30 дней?", chat_id=cb.from_user.id,
                              kb=kb([("Да, стереть", f"acc:wpy:{uid}"), ("Нет", f"acc:wpn:{uid}")]))
            return
        if action == "wpn":
            if msg is not None:
                await msg.edit_text("не стираю", reply_markup=None)
            await cb.answer()
            return
        if action == "wpy":
            answer = await access.revoke(uid, wipe=True)
            if msg is not None:
                await msg.edit_text(answer, reply_markup=None)
            await cb.answer(answer)
            return
        if action in ("bl", "us"):
            if msg is not None:
                text, markup = await (access.blocked_view(uid) if action == "bl" else access.users_view())
                await msg.edit_text(text, reply_markup=markup)
            await cb.answer()
            return
        if action == "rv":
            answer = await access.revoke(uid, wipe=False)
        elif action == "ub":
            answer = await access.unblock(uid)
        else:
            await cb.answer()
            return
        if msg is not None:
            blocked = (msg.text or "").startswith(BLOCKED_HEAD)
            text, markup = await (access.blocked_view(0) if blocked else access.users_view())
            await msg.edit_text(text, reply_markup=markup)
        await cb.answer(answer)

    person = Router(name="access-person")
    person.message.filter(F.chat.type == "private", _person)
    person.callback_query.filter(_person)

    @person.message(Command("export"))
    async def export(message: Message, ctx: AppContext) -> None:
        assert ctx.access is not None and ctx.owner.id is not None
        data = await ctx.access.export(ctx.owner.id)
        await message.reply_document(BufferedInputFile(data, filename="planner-export.zip"),
                                     caption="твои данные: база SQLite и файлы")

    @person.message(Command("forget"))
    async def forget(message: Message) -> None:
        await message.reply(FORGET_ASK, reply_markup=kb([("Да, удалить всё", "acc:fg"), ("Нет", "acc:fgno")]))

    @person.callback_query(F.data == "acc:yes")
    async def old_agree(cb: CallbackQuery) -> None:
        await cb.answer()  # he agreed long ago: the old button must not spin

    @person.callback_query(F.data.in_({"acc:fg", "acc:fgno"}))
    async def forget_button(cb: CallbackQuery, ctx: AppContext) -> None:
        access, uid = ctx.access, ctx.owner.id
        assert access is not None and uid is not None
        msg = cb.message if isinstance(cb.message, Message) else None
        if cb.data == "acc:fgno":
            await cb.answer()
            if msg is not None:
                await msg.edit_text("ничего не удаляю", reply_markup=None)
            return
        if not access.claim_forget(uid):  # a double tap: the first is already deleting (and waits for this one)
            await cb.answer(FORGETTING)
            return
        try:
            await cb.answer()
            if msg is not None:
                await msg.edit_text("удаляю…", reply_markup=None)
            await access.forget(uid)
        finally:
            access.release_forget(uid)

    router = Router(name="access")
    router.include_router(owner)
    router.include_router(person)
    return router
