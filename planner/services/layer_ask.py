"""A guest asks the owner for a layer only the owner turns on: the group's pairs
(features/study, st:on) and coaching (the coach feature, co:on).

The guest starts it — a row of the Mini App or a button under his /study and /coach; the owner decides on one card:
«Дать» runs the feature's own turn, the very function behind his /users button; «Не сейчас» closes the request and
tells the guest once, softly. One open request per layer, kept in the guest's base until he cancels it or the owner
answers; no reminder to either of them. A card at most once a WEEK per layer: asked again after a cancel or a «Не
сейчас», the request is open with no second card, and the owner sees it on the guest's /users row. The card holds
the guest's name only; in the owner's quiet hours it waits in his outbox like his other proactive lines.

The features register a `Layer` in ctx.layer_asks in on_startup, in both contexts: the guest's (his state) and the
owner's (the turn), so the core never imports them."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.services.access import named, who
from planner.services.notify import in_quiet_hours, ping_owner
from planner.settings import STATE
from planner.storage import log_tag
from planner.text.dates import MONTH_SHORT

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

PREFIX = "la:"  # la:ask:<key> (his button), la:ok:<key>:<uid> and la:no:<key>:<uid> (the owner's card)
KIND = "layer_ask"
WEEK = timedelta(days=7)
LOCK = "layer_ask.lock"
ASK_BUTTON = "Попросить"
GIVEN, NOT_NOW, STALE = "✅ включено", "— не сейчас", "Запрос уже снят."
ON_ALREADY = "Уже включено."
ASKED_ON = "Запрос уже отправлен {at}."
UNKNOWN = "Этого здесь нет."


@dataclass(frozen=True)
class Layer:
    key: str  # «gym», «study»: the API's word and the buttons'
    what: str  # «план тренировок»: «{имя} просит …», «просит … с 5 дек» on /users
    give: str  # the card's button: the /users button's own words
    sent: str  # his line after the press in the chat
    not_now: str  # his one line after «Не сейчас»
    has: Callable[[AppContext], Awaitable[bool]]  # his context: the layer is his already
    turn: Callable[[AppContext, int], Awaitable[str]]  # the owner's context: the /users button's function, «on»


def _key(layer: Layer) -> str:
    return f"{STATE}ask:{layer.key}"


def _lock(ctx: AppContext) -> asyncio.Lock:
    lock = ctx.extras.get(LOCK)
    if lock is None:
        lock = ctx.extras[LOCK] = asyncio.Lock()
    return lock


def _day(at: datetime) -> str:
    return f"{at.day} {MONTH_SHORT[at.month - 1]}"


async def _stored(ctx: AppContext, layer: Layer) -> dict[str, Any]:
    raw = await ctx.kv.get(_key(layer))
    return raw if isinstance(raw, dict) else {}


async def _close(ctx: AppContext, layer: Layer) -> None:
    await ctx.kv.set(_key(layer), {**await _stored(ctx, layer), "at": None})


async def _open(ctx: AppContext, layer: Layer) -> datetime | None:
    """When his open request was made; one the layer was turned on past (his /users button) is closed here."""
    at = (await _stored(ctx, layer)).get("at")
    if not at:
        return None
    if await layer.has(ctx):
        await _close(ctx, layer)
        return None
    return datetime.fromisoformat(at)


async def state(ctx: AppContext, layer: Layer) -> dict[str, Any]:
    if await layer.has(ctx):
        return {"state": "on", "at": None}
    at = await _open(ctx, layer)
    return {"state": "asked", "at": _day(at)} if at else {"state": "none", "at": None}


async def view(ctx: AppContext) -> dict[str, dict[str, Any]]:
    """The Mini App's `asks`: each layer this guest may ask for — none, asked (with its day) or on."""
    return {key: await state(ctx, layer) for key, layer in ctx.layer_asks.items()}


async def owner_lines(ctx: AppContext | None) -> list[str]:
    """His open requests on the owner's /users row: «просит план тренировок с 5 дек»."""
    if ctx is None:
        return []
    return [f"просит {layer.what} с {_day(at)}" for layer in ctx.layer_asks.values()
            if (at := await _open(ctx, layer)) is not None]


async def ask(ctx: AppContext, key: str) -> str | None:
    """His request (his own context: the uid is the signed one); None when it is open now, else why not: unknown
    (no such layer here, or the owner's context), on (his already), asked (open already)."""
    layer = ctx.layer_asks.get(key)
    if layer is None or ctx.runs_instance or ctx.owner.id is None:
        return "unknown"
    async with _lock(ctx):
        if await layer.has(ctx):
            return "on"
        if await _open(ctx, layer) is not None:
            return "asked"
        now = ctx.clock.now()
        last = (await _stored(ctx, layer)).get("card")
        fresh = not isinstance(last, str) or now.date() - date.fromisoformat(last) >= WEEK
        await ctx.kv.set(_key(layer), {"at": now.isoformat(), "card": now.date().isoformat() if fresh else last})
    if fresh:
        await _card(ctx, layer)
    log.info("%s asked for %s%s", log_tag(ctx.owner.id), key, "" if fresh else " (no card: one this week)")
    return None


async def cancel(ctx: AppContext, key: str) -> bool:
    """His «Отменить запрос»: False when nothing was open."""
    layer = ctx.layer_asks.get(key)
    if layer is None:
        return False
    async with _lock(ctx):
        if await _open(ctx, layer) is None:
            return False
        await _close(ctx, layer)
    return True


def _main(ctx: AppContext) -> AppContext | None:
    """The owner's context, reached through the access facade the guest's context holds."""
    return getattr(ctx.access, "main", None)


async def _card(ctx: AppContext, layer: Layer) -> None:
    """The one card: the owner's private chat at once, or his outbox («бот») till his quiet hours end."""
    main, uid = _main(ctx), ctx.owner.id
    if main is None or uid is None:
        log.warning("%s: no owner's context for the request card", log_tag(uid))
        return
    row = (getattr(ctx.access, "users", None) or {}).get(uid)
    text = f"{who(row) if row is not None else '<b>без имени</b>'} просит {layer.what}"
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=layer.give, callback_data=f"{PREFIX}ok:{layer.key}:{uid}"),
        InlineKeyboardButton(text="Не сейчас", callback_data=f"{PREFIX}no:{layer.key}:{uid}")]])
    try:
        if in_quiet_hours(main.clock.now(), await main.kv.get("quiet_hours")):
            await main.notifier.send(KIND, text, topic="bot", kb=markup)
        else:
            await ping_owner(main, text, who=KIND, kb=markup)
    except Exception:  # noqa: BLE001 - the request stands: the owner sees it on /users
        log.warning("%s: the request card did not go", log_tag(uid))


async def answer(main: AppContext, key: str, uid: int, give: bool) -> str:
    """The owner's «Дать» or «Не сейчас» on a card: what the card says after it. Only an open request is answered:
    a cancelled or answered one changes nothing."""
    layer = main.layer_asks.get(key)
    guest = main.tenants.get(uid) if main.tenants is not None else None
    mine = guest.layer_asks.get(key) if guest is not None else None
    if layer is None or guest is None or mine is None:
        return STALE
    async with _lock(guest):
        if await _open(guest, mine) is None:
            return STALE
        await _close(guest, mine)
    if give:
        await layer.turn(main, uid)
        return GIVEN
    try:
        line = named(mine.not_now, str(await main.kv.get("owner_name") or ""))
        await guest.notifier.send(KIND, line, topic="bot")  # his quiet hours: his outbox
    except Exception:  # noqa: BLE001 - e.g. he blocked the bot: the request is closed all the same
        log.warning("%s: «не сейчас» was not said", log_tag(uid))
    return NOT_NOW


def ask_button(key: str) -> InlineKeyboardMarkup:
    """Under his /study and /coach before the layer is his: the chat way to ask."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=ASK_BUTTON, callback_data=f"{PREFIX}ask:{key}")]])


async def ask_line(ctx: AppContext, key: str) -> str:
    """His line after the chat button: sent, open already (with its day), his already."""
    why = await ask(ctx, key)
    layer = ctx.layer_asks.get(key)
    if why == "unknown" or layer is None:
        return UNKNOWN
    if why == "on":
        return ON_ALREADY
    if why == "asked":
        return ASKED_ON.format(at=(await state(ctx, layer))["at"])
    main = _main(ctx)
    return named(layer.sent, str(await main.kv.get("owner_name") or "") if main is not None else "")
