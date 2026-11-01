"""The production wiring of aiogram: one place that app.py and the tests both use."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import Dispatcher

from planner.bot import handlers_cards, handlers_core, handlers_messages
from planner.bot.errors import build_error_handler
from planner.bot.middleware import AccessMiddleware, InFlightMiddleware
from planner.bot.quiet import GroupOutput, QuietTopics

if TYPE_CHECKING:
    from aiogram import Bot

    from planner.context import AppContext


def install_session_middlewares(bot: Bot, ctx: AppContext) -> None:
    bot.session.middleware(QuietTopics(ctx))  # never post into summary/itmo
    bot.session.middleware(GroupOutput(ctx))  # the groupmates' chat: the study layer's own sends only


def build_dispatcher(ctx: AppContext) -> Dispatcher:
    dp = Dispatcher()
    dp["ctx"] = ctx
    dp.errors.register(build_error_handler(ctx))  # a failed handler: the log and one line to the owner in «бот»
    dp.update.outer_middleware(InFlightMiddleware())
    gates = [g for g in (f.gate_router() for f in ctx.features) if g is not None]
    dp.update.outer_middleware(AccessMiddleware(ctx.settings, group_open=bool(gates)))
    for gate in gates:  # chats of a feature's own (the groupmates' chat) before any owner command
        dp.include_router(gate)
    dp.include_router(handlers_core.build_router())  # commands first, so features never swallow them
    for feature in ctx.features:
        router = feature.router()
        if router is not None:
            dp.include_router(router)
    dp.include_router(handlers_cards.build_router())
    dp.include_router(handlers_messages.build_router())
    return dp
