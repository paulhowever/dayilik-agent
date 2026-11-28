
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Protocol

import httpx
from aiogram.types import MenuButtonDefault, MenuButtonWebApp, WebAppInfo

from planner.features.base import JobSpec
from planner.storage import log_tag

if TYPE_CHECKING:
    from collections.abc import Iterable

    from planner.context import AppContext

log = logging.getLogger("planner.webapp.menu")

MENU = "webapp:menu"  # the MenuButtons on the owner's extras (decisions.revoke finds it there)
TEXT = "…"
TIMEOUT = 5.0
# The «/» menu of each one's private chat: a few lines; the rest of the commands still work
GUEST_COMMANDS = [("day", "сегодня и завтра"), ("week", "неделя вперёд"), ("undo", "отменить последнее"),
                  ("help", "что я умею")]
OWNER_COMMANDS = [("day", "сегодня и завтра"), ("dd", "дедлайны, дела без даты и заметки"), ("pairs", "пары группы"),
                  ("markets", "рынки сейчас"), ("undo", "отменить последнее"), ("help", "что я умею")]


class CommandsTg(Protocol):
    async def set_commands(self, commands: list[tuple[str, str]], *, chat_id: int) -> None: ...


class MenuBot(Protocol):
    async def set_chat_menu_button(self, *, chat_id: int, menu_button: Any) -> Any: ...


async def current_url(settings: Any, transport: httpx.AsyncBaseTransport | None = None) -> str | None:
    """The address Telegram opens, or None: the server is off, nothing is configured, or the tunnel is silent."""
    if not settings.webapp_port:
        return None
    if settings.webapp_url:
        return settings.webapp_url
    if not settings.webapp_tunnel:
        return None
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, transport=transport) as client:
            resp = await client.get(f"http://{settings.webapp_tunnel}/quicktunnel")
            resp.raise_for_status()
            hostname = resp.json().get("hostname")
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        log.warning("webapp: the tunnel did not answer (%s)", type(exc).__name__)
        return None
    return f"https://{hostname}" if isinstance(hostname, str) and hostname else None


def people(ctx: Any) -> list[int]:
    found = [ctx.owner.id] if ctx.owner.id is not None else []
    if ctx.access is not None:
        found += [uid for uid, u in ctx.access.users.items()
                  if u.status == "approved" and u.consent_at is not None and uid not in found]
    return found


class MenuButtons:
    def __init__(self, bot: MenuBot) -> None:
        self.bot = bot
        self.placed: dict[int, str] = {}
        self.commanded: set[int] = set()  # whose «/» menu is set; a restart sets everyone's once again

    async def sync_commands(self, tg: CommandsTg, owner_id: int | None, uids: Iterable[int]) -> None:
        """The «/» menu of each one's private chat, once: the owner's six lines, a guest's four."""
        for uid in uids:
            if uid in self.commanded:
                continue
            try:
                await tg.set_commands(OWNER_COMMANDS if uid == owner_id else GUEST_COMMANDS, chat_id=uid)
            except Exception as exc:  # noqa: BLE001 - he blocked the bot, a flood wait: the next run tries again
                log.warning("webapp: commands not set for %s (%s)", log_tag(uid), type(exc).__name__)
                continue
            self.commanded.add(uid)

    async def sync(self, url: str | None, uids: Iterable[int]) -> int:
        if url is None:
            return 0
        done = 0
        for uid in uids:
            if self.placed.get(uid) == url:
                continue
            try:
                await self.bot.set_chat_menu_button(
                    chat_id=uid, menu_button=MenuButtonWebApp(text=TEXT, web_app=WebAppInfo(url=url)))
            except Exception as exc:  # noqa: BLE001 - he blocked the bot, a flood wait: the next run tries again
                log.warning("webapp: menu button not set for %s (%s)", log_tag(uid), type(exc).__name__)
                continue
            self.placed[uid] = url
            done += 1
        if done:
            log.info("webapp: menu button set for %d people", done)
        return done

    async def reset(self, uid: int) -> None:
        self.placed.pop(uid, None)
        self.commanded.discard(uid)  # back in: his menu is set again
        try:
            await self.bot.set_chat_menu_button(chat_id=uid, menu_button=MenuButtonDefault())
        except Exception as exc:  # noqa: BLE001 - a nicety, never the revoke's failure
            log.warning("webapp: menu button not reset for %s (%s)", log_tag(uid), type(exc).__name__)


async def _menu_job(ctx: AppContext) -> None:
    menu = ctx.extras.get(MENU)
    if menu is not None:
        await menu.sync_commands(ctx.tg, ctx.owner.id, people(ctx))
        await menu.sync(await current_url(ctx.settings), people(ctx))


async def place(ctx: AppContext, uid: int) -> None:
    menu = ctx.extras.get(MENU)
    if menu is not None:
        await menu.sync_commands(ctx.tg, ctx.owner.id, [uid])
        await menu.sync(await current_url(ctx.settings), [uid])


def install(ctx: AppContext, bot: MenuBot) -> JobSpec:
    """The owner's process: the buttons on his extras and the job that keeps them pointing at the address."""
    ctx.extras[MENU] = MenuButtons(bot)
    return JobSpec("core.webapp_menu", _menu_job, interval_seconds=300, after_start=_menu_job)
