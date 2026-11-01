"""Service entry point: bot polling + scheduler in one asyncio process."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import LinkPreviewOptions

from planner import liveness
from planner.bot.dispatcher import build_dispatcher, install_session_middlewares
from planner.clock import Clock
from planner.config import Settings
from planner.context import build_context
from planner.lifecycle import shutdown
from planner.scheduler import CORE_JOBS, Scheduler
from planner.storage import prepare_owner
from planner.tenants import Tenants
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
    # Before any base is opened: the owner's data moves from data/ to data/users/<OWNER_ID>/ once (backup first).
    layout, problem = prepare_owner(settings, now=Clock(settings.tz).now())
    ctx = await build_context(settings, tg=BotMessenger(bot, settings.planner_chat_id), layout=layout)
    if problem:
        try:
            await ctx.tg.send(problem, thread_id=await ctx.bot_thread())
        except Exception:  # noqa: BLE001 - the line is a bonus, the start goes on
            log.warning("could not report the storage problem")

    install_session_middlewares(bot, ctx)
    liveness.install(bot, settings.data_dir)  # the heartbeat follows real Bot API successes, 409 leaves a marker
    ctx.tenants = Tenants(ctx)
    dp = build_dispatcher(ctx, ctx.tenants)

    scheduler = Scheduler(ctx)
    ctx.scheduler = scheduler
    jobs = list(CORE_JOBS)
    for feature in ctx.features:
        jobs += feature.jobs()
    await scheduler.start(jobs)
    try:  # the owner's pinned plan may predate the bot: read it once at start (edits arrive live)
        from planner.services.pinned import sync_pinned

        await sync_pinned(ctx)
    except Exception:
        log.exception("reading the pinned message failed")
    log.info("planner bot started: %d features, %d jobs, setup_mode=%s",
             len(ctx.features), len(jobs), settings.setup_mode)
    try:
        # A 50 s long poll answers as fast as a 10 s one (Telegram replies on the first update) with 5x fewer calls.
        # The session stays open after polling: handlers still finishing may reply.
        await dp.start_polling(bot, polling_timeout=50, close_bot_session=False,
                               allowed_updates=["message", "edited_message", "callback_query"])
    finally:
        await shutdown(ctx, close_session=bot.session.close())


def run() -> None:
    asyncio.run(main())
