"""Service entry point: bot polling + scheduler in one asyncio process."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import LinkPreviewOptions

from planner.bot import handlers_cards, handlers_core, handlers_messages
from planner.bot.middleware import AccessMiddleware
from planner.bot.quiet import QuietTopics
from planner.config import Settings
from planner.context import build_context
from planner.scheduler import CORE_JOBS, Scheduler
from planner.tg import BotMessenger

log = logging.getLogger("planner")


def setup_logging() -> None:
    # Only ids and event kinds are ever logged, never message text.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


async def main() -> None:
    setup_logging()
    settings = Settings()
    if not settings.bot_token:
        raise SystemExit("BOT_TOKEN is not set")
    bot = Bot(
        settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview=LinkPreviewOptions(is_disabled=True)),
    )
    ctx = await build_context(settings, tg=BotMessenger(bot, settings.planner_chat_id))

    bot.session.middleware(QuietTopics(ctx))  # never post into summary/itmo
    dp = Dispatcher()
    dp["ctx"] = ctx
    dp.update.outer_middleware(AccessMiddleware(settings))
    dp.include_router(handlers_core.router)  # commands first, so features never swallow them
    for feature in ctx.features:
        router = feature.router()
        if router is not None:
            dp.include_router(router)
    dp.include_router(handlers_cards.router)
    dp.include_router(handlers_messages.router)

    scheduler = Scheduler(ctx)
    ctx.scheduler = scheduler
    jobs = list(CORE_JOBS)
    for feature in ctx.features:
        jobs += feature.jobs()
    await scheduler.start(jobs)
    try:  # the owner's pinned plan may predate the bot: read it once at start (edits arrive live)
        from planner.services.dedupe import merge_existing
        from planner.services.pinned import sync_pinned

        await merge_existing(ctx)
        await sync_pinned(ctx)
    except Exception:
        log.exception("reading the pinned message failed")
    log.info("planner bot started: %d features, %d jobs, setup_mode=%s",
             len(ctx.features), len(jobs), settings.setup_mode)
    try:
        await dp.start_polling(bot, polling_timeout=50,
                               allowed_updates=["message", "edited_message", "callback_query"])
    finally:
        scheduler.shutdown()
        await ctx.db.close()
        await bot.session.close()


def run() -> None:
    asyncio.run(main())
