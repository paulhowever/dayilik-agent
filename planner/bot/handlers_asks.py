"""Buttons of a layer request (services/layer_ask): a guest's «Попросить» under his /study and /coach, the owner's
«Дать» and «Не сейчас» on the request card."""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, Message

from planner.services import layer_ask

if TYPE_CHECKING:
    from planner.context import AppContext


async def _owner(cb: CallbackQuery, ctx: AppContext) -> bool:
    return ctx.runs_instance and ctx.owner.is_owner(cb.from_user.id)


async def _person(_cb: CallbackQuery, ctx: AppContext) -> bool:
    return not ctx.runs_instance


async def _edit(cb: CallbackQuery, text: str) -> None:
    if isinstance(cb.message, Message):
        with suppress(TelegramBadRequest):  # «message is not modified»: a second tap
            await cb.message.edit_text(text, reply_markup=None)


def build_router() -> Router:
    router = Router(name="layer-asks")

    @router.callback_query(F.data.startswith(f"{layer_ask.PREFIX}ask:"), _person)
    async def _ask(cb: CallbackQuery, ctx: AppContext) -> None:
        line = await layer_ask.ask_line(ctx, (cb.data or "").rsplit(":", 1)[-1])
        await cb.answer()
        await _edit(cb, line)

    @router.callback_query(F.data.regexp(r"^la:(ok|no):[a-z]+:\d+$"), _owner)
    async def _answer(cb: CallbackQuery, ctx: AppContext) -> None:
        _, action, key, uid = (cb.data or "").split(":")
        said = await layer_ask.answer(ctx, key, int(uid), action == "ok")
        await cb.answer(said)
        if isinstance(cb.message, Message):  # the card keeps the name, the answer under it, no buttons
            await _edit(cb, f"{cb.message.html_text}\n{said}")

    @router.callback_query(F.data.startswith(layer_ask.PREFIX))
    async def _not_his(cb: CallbackQuery) -> None:  # the guest on the owner's card, the owner on «Попросить»
        await cb.answer()

    return router
