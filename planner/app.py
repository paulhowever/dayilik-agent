"""Service entry point: bot polling + scheduler in one asyncio process."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import LinkPreviewOptions

from planner import liveness, logtag
from planner.bot.dispatcher import build_dispatcher, install_session_middlewares
from planner.clock import Clock
from planner.config import Settings
from planner.context import AppContext, build_context, build_tenant
from planner.db import Database
from planner.lifecycle import shutdown
from planner.scheduler import CORE_JOBS, Scheduler
from planner.services.access import COMMON_DB, PROFILE, PROFILE_SHORT, Access
from planner.storage import prepare_owner
from planner.packs import guest_features
from planner.repo.users import ChatsRepo
from planner.tenants import Tenants
from planner.tg import BotMessenger, set_profile

log = logging.getLogger("planner")


def setup_logging() -> None:
    # Only ids and event kinds are ever logged, never message text.
    logging.basicConfig(level=logging.INFO, format=logtag.LOG_FORMAT)
    logtag.install()
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


async def main() -> None:
    os.umask(0o077)  # first: every folder and file the bot makes from here is its own user's only (700 / 600)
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
    try:  # the instance owner's group, when he bound one (the registry), over PLANNER_CHAT_ID of .env
        settings.planner_chat_id = await owner_chat(settings)
    except Exception:  # the .env value as it is: the registry is a bonus at start
        log.exception("reading the owner's chat from the registry failed")
    # Solo mode (no PLANNER_CHAT_ID): the owner's private chat is his only chat.
    ctx = await build_context(settings, tg=BotMessenger(bot, settings.planner_chat_id or settings.owner_id),
                              layout=layout)
    if problem:
        try:
            await ctx.tg.send(problem, thread_id=await ctx.bot_thread())
        except Exception:  # noqa: BLE001 - the line is a bonus, the start goes on
            log.warning("could not report the storage problem")

    try:  # the profile a stranger sees before /start; its picture the owner sets in BotFather
        await set_profile(bot, PROFILE, PROFILE_SHORT)
    except Exception:  # noqa: BLE001 - the profile is a bonus, the start goes on
        log.warning("could not set the bot's profile")
    install_session_middlewares(bot, ctx)
    liveness.install(bot, settings.data_dir)  # the heartbeat follows real Bot API successes, 409 leaves a marker
    ctx.tenants = Tenants(ctx)  # the approved people's contexts join it (start_access)
    dp = build_dispatcher(ctx, ctx.tenants)

    scheduler = Scheduler(ctx)
    ctx.scheduler = scheduler
    from planner.webapp.menu import install as install_menu

    jobs = [*CORE_JOBS, install_menu(ctx, bot)]  # the Mini App's menu button: a no-op while WEBAPP_PORT=0
    for feature in ctx.features:
        jobs += feature.jobs()
    await scheduler.start(jobs)
    people: asyncio.Task | None = None
    if not settings.setup_mode and settings.owner_id is not None:
        people = await start_access(ctx, bot)
    try:  # the owner's pinned plan may predate the bot: read it once at start (edits arrive live)
        from planner.services.pinned import sync_pinned

        await sync_pinned(ctx)
    except Exception:
        log.exception("reading the pinned message failed")
    from planner.webapp.server import start_webapp

    await start_webapp(ctx)  # the Mini App: WEBAPP_PORT=0 (the default) starts nothing
    log.info("planner bot started: %d features, %d jobs, setup_mode=%s",
             len(ctx.features), len(jobs), settings.setup_mode)
    try:
        # A 50 s long poll answers as fast as a 10 s one (Telegram replies on the first update) with 5x fewer calls.
        # The session stays open after polling: handlers still finishing may reply.
        await dp.start_polling(bot, polling_timeout=50, close_bot_session=False,
                               allowed_updates=["message", "edited_message", "callback_query", "my_chat_member"])
    finally:
        if people is not None and not people.done():  # stopped while the people still open: the rest stay closed
            people.cancel()
            await asyncio.gather(people, return_exceptions=True)
        await shutdown(ctx, close_session=bot.session.close())


async def owner_chat(settings: Settings) -> int | None:
    """His planner chat: his row in the registry «chat → person» (data/common.db) when there is one, else
    PLANNER_CHAT_ID. No common.db yet (a first start): .env, and nothing is created."""
    path = Path(settings.data_dir) / COMMON_DB
    if settings.owner_id is None or not path.exists():
        return settings.planner_chat_id
    common = Database(str(path), core=False)
    await common.connect()
    try:
        repo = ChatsRepo(common)
        await repo.setup()
        found = await repo.chat_of(settings.owner_id)
    finally:
        await common.close()
    return found if found is not None else settings.planner_chat_id


async def start_access(ctx: AppContext, bot: Bot) -> asyncio.Task | None:
    """data/common.db and the requests now; every approved person's context in the task it returns, so the owner's
    polling starts without waiting for them. None: the table did
    not load, nobody else is let in until the next start."""
    settings = ctx.settings
    common = Database(str(Path(settings.data_dir) / COMMON_DB), core=False)
    await common.connect()

    tenants = ctx.tenants
    assert tenants is not None
    try:  # before the people's contexts: each opens on his own group when he bound one
        await tenants.load_chats(ChatsRepo(common))
    except Exception:  # their groups stay silent until the next start, their private chats work
        log.exception("loading the chat registry failed")

    async def open_tenant(user_id: int, db: Database | None = None) -> AppContext:
        chat = tenants.chat_of(user_id)
        return await build_tenant(ctx, user_id, tg=BotMessenger(bot, chat or user_id), db=db, chat_id=chat,
                                  features=guest_features(ctx.features))

    tenants.opener = open_tenant

    async def member(user_id: int) -> bool | None:
        if settings.group_chat_id is None:
            return None
        found = await bot.get_chat_member(settings.group_chat_id, user_id)
        return found.status not in ("left", "kicked")

    ctx.access = Access(ctx, common, open_tenant=open_tenant, member=member)
    try:
        await ctx.access.load_rows()
    except Exception:  # the owner's planner runs on: nobody else is let in until the next start
        log.exception("loading the access table failed")
        return None
    log.info("access: %d rows, %d people to start", len(ctx.access.users), len(ctx.access.starting))
    return asyncio.create_task(_start_people(ctx.access), name="access:start_people")


async def _start_people(access: Access) -> None:
    try:
        await access.start_people()
    except Exception:  # each person's failure is already his own line to the owner; this is the loop itself
        log.exception("starting the people failed")
    log.info("access: %d people active", len(access.tenants.contexts()) - 1)


def run() -> None:
    asyncio.run(main())
