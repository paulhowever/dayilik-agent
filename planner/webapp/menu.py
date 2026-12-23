"""Where the Mini App lives and the «daylik» menu button.

The address: WEBAPP_URL when set, else the quick tunnel's hostname from cloudflared's metrics (GET /quicktunnel).
A core job every 5 minutes sets the button in each one's private chat when his address changed; a silent tunnel
touches nothing. One whose request waits, or who is let in and has not agreed, gets the same «daylik»: the app shows
him the door (/api/status only). The same job sets the «/» menu of those in once, address or not, and
takes the button from one who is out. /start and «Согласен» place it at once, a rejection or a revoke takes it
at once (place, take); the job is the safety net.
The address never goes into a message or a log line: it dies with the tunnel."""

from __future__ import annotations

import logging
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any, Protocol

import httpx
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonDefault, MenuButtonWebApp, WebAppInfo

from planner.features.base import JobSpec
from planner.storage import log_tag

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

    from planner.context import AppContext

log = logging.getLogger("planner.webapp.menu")

MENU = "webapp:menu"  # the MenuButtons on the owner's extras (decisions.revoke finds it there)
TEXT = "daylik"  # the app's name, the same at the door and after consent
DOOR = TEXT  # the button of one who is not in yet: one app, one name
OPEN_TEXT = "Открыть daylik"  # the web_app button under the live entry message
TUNE_TEXT = "Настроить утро"  # the same under the welcome while the setup is open
TIMEOUT = 5.0
# The «/» menu of each one's private chat: a few lines; the rest of the commands still work
GUEST_COMMANDS = [("day", "сегодня и завтра"), ("week", "неделя вперёд"), ("undo", "отменить последнее"),
                  ("help", "что я умею")]
OWNER_COMMANDS = [("day", "сегодня и завтра"), ("dd", "дедлайны, дела без даты и заметки"), ("pairs", "пары группы"),
                  *([("markets", "рынки сейчас")] if find_spec("planner.features.markets") else []),  # its own command
                  ("undo", "отменить последнее"), ("help", "что я умею")]


class CommandsTg(Protocol):
    async def set_commands(self, commands: list[tuple[str, str]], *, chat_id: int) -> None: ...


class MenuBot(Protocol):
    async def set_chat_menu_button(self, *, chat_id: int, menu_button: Any) -> Any: ...
    async def edit_message_reply_markup(self, *, chat_id: int, message_id: int, reply_markup: Any) -> Any: ...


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


def open_markup(url: str, *, here: bool = False, text: str = OPEN_TEXT) -> InlineKeyboardMarkup:
    """«Открыть daylik» (or the welcome's «Настроить утро»); here: «Здесь, в чате» under it (the let-in message)."""
    from planner.services.access import HERE, HERE_TEXT  # lazy: the services import this module

    rows = [[InlineKeyboardButton(text=text, web_app=WebAppInfo(url=url))]]
    if here:
        rows.append([InlineKeyboardButton(text=HERE_TEXT, callback_data=HERE)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def entry_markup(ctx: Any) -> InlineKeyboardMarkup | None:
    """The «Открыть daylik» button for a live entry message from the current address; None: no address, no button."""
    url = await current_url(ctx.settings)
    return open_markup(url) if url else None


def remember(ctx: Any, uid: int, msg_id: int | None, markup: InlineKeyboardMarkup | None) -> None:
    """That message went out with this markup: the job leaves it alone until the address changes."""
    menu = ctx.extras.get(MENU)
    web_app = markup.inline_keyboard[0][0].web_app if markup is not None else None
    if menu is None or msg_id is None or web_app is None:
        return
    menu.lines[uid] = (msg_id, web_app.url)


def people(ctx: Any) -> list[int]:
    """The owner, every approved person and every one whose request waits: the ones whose private chat gets the
    button. Only rows of the access table: nobody who never sent /start."""
    found = [ctx.owner.id] if ctx.owner.id is not None else []
    if ctx.access is not None:
        found += [uid for uid, u in ctx.access.users.items()
                  if u.status in ("pending", "approved") and uid not in found]
    return found


def at_door(ctx: Any, uid: int) -> bool:
    """His request waits, or he is let in and has not agreed: no base yet, the app shows him the door."""
    user = ctx.access.users.get(uid) if ctx.access is not None and uid != ctx.owner.id else None
    return user is not None and user.status in ("pending", "approved") and user.consent_at is None


class MenuButtons:
    def __init__(self, bot: MenuBot) -> None:
        self.bot = bot
        self.placed: dict[int, tuple[str, str]] = {}  # whose button points where, with which text; a restart sets
        # everyone's once again
        self.unreset: set[int] = set()  # whose default button Telegram refused: the job tries again
        self.commanded: set[int] = set()  # whose «/» menu is set; a restart sets everyone's once again
        self.lines: dict[int, tuple[int, str]] = {}  # whose live entry message carries which address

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

    async def sync(self, url: str | None, uids: Iterable[int], door: Collection[int] = ()) -> int:
        """Sets the button where it points elsewhere or nowhere (the door and the app share one name); returns
        how many were set. None: nothing changes."""
        if url is None:
            return 0
        done = 0
        for uid in uids:
            text = DOOR if uid in door else TEXT
            if self.placed.get(uid) == (url, text):
                continue
            try:
                await self.bot.set_chat_menu_button(
                    chat_id=uid, menu_button=MenuButtonWebApp(text=text, web_app=WebAppInfo(url=url)))
            except Exception as exc:  # noqa: BLE001 - he blocked the bot, a flood wait: the next run tries again
                log.warning("webapp: menu button not set for %s (%s)", log_tag(uid), type(exc).__name__)
                continue
            self.placed[uid] = (url, text)
            done += 1
        if done:
            log.info("webapp: menu button set for %d people", done)
        return done

    async def sync_lines(self, url: str | None, waiting: dict[int, tuple[int, bool, str]]) -> int:
        """Points the keyboard of each waiting person's live entry message at the address, one call per message.
        A message that is gone or not editable is skipped (an info line, no retry). None: nothing changes."""
        for uid in set(self.lines) - set(waiting):
            del self.lines[uid]  # his step is over
        if url is None:
            return 0
        done = 0
        for uid, (msg_id, here, text) in waiting.items():
            if self.lines.get(uid) == (msg_id, url):
                continue
            self.lines[uid] = (msg_id, url)  # also on a refusal: no second try for this address
            try:
                await self.bot.edit_message_reply_markup(
                    chat_id=uid, message_id=msg_id, reply_markup=open_markup(url, here=here, text=text))
            except Exception as exc:  # noqa: BLE001 - not modified, gone, older than 48 hours, he blocked the bot
                log.info("webapp: entry message %s of %s not re-pointed (%s)", msg_id, log_tag(uid), type(exc).__name__)
                continue
            done += 1
        return done

    async def reset(self, uid: int) -> None:
        """Out (rejected, banned, revoked): his chat goes back to the command menu."""
        self.placed.pop(uid, None)
        self.commanded.discard(uid)  # back in: his menu is set again
        try:
            await self.bot.set_chat_menu_button(chat_id=uid, menu_button=MenuButtonDefault())
        except Exception as exc:  # noqa: BLE001 - a nicety, never the revoke's failure
            log.warning("webapp: menu button not reset for %s (%s)", log_tag(uid), type(exc).__name__)
            self.unreset.add(uid)
            return
        self.unreset.discard(uid)

    async def prune(self, keep: Iterable[int]) -> None:
        """Whose button this process set, or failed to take, and who is out now: the default menu again."""
        for uid in sorted((set(self.placed) | self.unreset) - set(keep)):
            await self.reset(uid)


async def _menu_job(ctx: AppContext) -> None:
    menu = ctx.extras.get(MENU)
    if menu is None:
        return
    everyone = people(ctx)
    door = {uid for uid in everyone if at_door(ctx, uid)}
    if ctx.access is None or ctx.access.loaded:  # an unread table is not «everyone left»
        await menu.prune(everyone)
    await menu.sync_commands(ctx.tg, ctx.owner.id, [uid for uid in everyone if uid not in door])  # no address needed
    url = await current_url(ctx.settings)
    await menu.sync(url, everyone, door)
    if ctx.access is not None:  # «заявка ушла» of one whose request waits; «пустили» until he picks the chat; the
        waiting: dict[int, tuple[int, bool, str]] = {}  # welcome with «Настроить утро» until «Готово»
        for uid, u in ctx.access.users.items():
            if u.status == "pending":
                if (msg := await ctx.access.repo.request_line(uid)) is not None:
                    waiting[uid] = (msg, False, OPEN_TEXT)
            elif u.status == "approved" and u.consent_at is None:  # «пустили» while it still carries the invitation
                if (msg := await ctx.access.invite_open(uid)) is not None:
                    waiting[uid] = (msg, True, OPEN_TEXT)
            elif u.status == "approved" and (msg := await ctx.access.setup_line(uid)) is not None:  # agreed
                waiting[uid] = (msg, False, TUNE_TEXT)
        await menu.sync_lines(url, waiting)


async def place(ctx: AppContext, uid: int) -> None:
    """His request was sent or he just got in: the button at once, and the «/» menu once in. No address or Telegram
    refuses: the next run of the job."""
    menu = ctx.extras.get(MENU)
    if menu is None:
        return
    door = at_door(ctx, uid)
    if not door:  # before «Согласен» his commands do nothing
        await menu.sync_commands(ctx.tg, ctx.owner.id, [uid])
    await menu.sync(await current_url(ctx.settings), [uid], {uid} if door else ())


async def take(ctx: AppContext, uid: int) -> None:
    """Rejected, banned or revoked before he agreed: the button goes at once; a refusal is the job's to retry."""
    menu = ctx.extras.get(MENU)
    if menu is not None:
        await menu.reset(uid)


def install(ctx: AppContext, bot: MenuBot) -> JobSpec:
    """The owner's process: the buttons on his extras and the job that keeps them pointing at the address."""
    ctx.extras[MENU] = MenuButtons(bot)
    return JobSpec("core.webapp_menu", _menu_job, interval_seconds=300, after_start=_menu_job)
