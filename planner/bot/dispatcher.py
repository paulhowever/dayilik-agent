"""The production wiring of aiogram: one place that app.py and the tests both use."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiogram import Dispatcher

from planner.bot import handlers_access, handlers_asks, handlers_cards, handlers_core, handlers_messages
from planner.bot.errors import build_error_handler
from planner.bot.middleware import AccessMiddleware, InFlightMiddleware, SeenUpdates
from planner.bot.plan_commands import PlanTopicCommands
from planner.bot.quiet import GroupOutput, QuietTopics
from planner.bot.trace import TraceSends, TraceUpdates
from planner.bot.trace import build_router as build_trace_router
from planner.bot.usage import IgnoredTopics, UsageMiddleware

if TYPE_CHECKING:
    from aiogram import Bot, Router

    from planner.context import AppContext
    from planner.features.base import Feature
    from planner.tenants import Tenants

OBSERVERS = ("message", "edited_message", "callback_query", "my_chat_member")


def install_session_middlewares(bot: Bot, ctx: AppContext) -> None:
    bot.session.middleware(QuietTopics(ctx))  # never post into summary/itmo
    bot.session.middleware(GroupOutput(ctx))  # the groupmates' chat: the study layer's own sends only
    bot.session.middleware(TraceSends())  # what answered a traced message (services/trace)


def only_where_on(router: Router, feature: Feature) -> Router:
    """The feature's handlers answer only in a context that has it (a person's list is explicit):
    the routers are the process's, the update's context is chosen per person by the access middleware."""

    async def on(_event: object, ctx: AppContext) -> bool:  # async: a sync filter would run in a thread
        return feature in ctx.features

    for r in router.chain_tail:
        for name in OBSERVERS:
            r.observers[name].filter(on)
    return router


def build_dispatcher(ctx: AppContext, tenants: Tenants | None = None) -> Dispatcher:
    """Access check (it picks the update's context), then core commands, the features in order, cards and plain
    messages last."""
    dp = Dispatcher()
    dp["ctx"] = ctx  # the owner's; an approved person's update gets his own from AccessMiddleware
    dp.errors.register(build_error_handler(ctx))  # a failed handler: the log and one line to the owner in «бот»
    dp.update.outer_middleware(InFlightMiddleware())
    dp.update.outer_middleware(SeenUpdates())  # a copy delivered again: dropped; in flight first, so a shutdown waits
    gates = [only_where_on(g, f) for f in ctx.features if (g := f.gate_router()) is not None]
    dp.update.outer_middleware(AccessMiddleware(ctx.settings, group_open=bool(gates), tenants=tenants))
    dp.update.outer_middleware(IgnoredTopics())  # docs and the like: no handler ever sees them
    dp.update.outer_middleware(UsageMiddleware())  # inside the access check: the person's own context is chosen
    dp.update.outer_middleware(PlanTopicCommands())  # his command in summary/itmo: answered in «бот», then deleted
    dp.update.outer_middleware(TraceUpdates())  # the way of his message, in memory: /why
    for gate in gates:  # chats of a feature's own (the groupmates' chat) before any owner command
        dp.include_router(gate)
    dp.include_router(handlers_core.build_router())  # commands first, so features never swallow them
    dp.include_router(build_trace_router())  # /why, the owner's alone
    dp.include_router(handlers_access.build_router())  # /users and the request cards; a person's /export, /forget
    dp.include_router(handlers_asks.build_router())  # a guest asks for a layer, the owner's card answers
    for feature in ctx.features:
        router = feature.router()
        if router is not None:
            dp.include_router(only_where_on(router, feature))
    dp.include_router(handlers_cards.build_router())
    dp.include_router(handlers_messages.build_router())
    return dp
