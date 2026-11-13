"""/classes: the class timetable."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from planner.context import AppContext
from planner.features.schedule import service


def build_router() -> Router:
    router = Router(name="schedule")

    @router.message(Command("classes"))
    async def classes_cmd(message: Message, ctx: AppContext) -> None:
        await message.reply(await service.overview(ctx))

    return router
