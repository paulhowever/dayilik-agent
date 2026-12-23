"""A person's calendar feed: his dated items as one ICS file at a secret
address that his phone's, Google's or Yandex's calendar subscribes to. Read only and no passwords: the guest's way to
«ничего не вносить руками», since the CalDAV port is the owner's alone (context.build_tenant gives a guest none).

The token lives in his own base (kv TOKEN), so /forget and the end of his access take it with the base, and a new one
kills the old address at once. The address is a secret: never logged, never in a group chat.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import secrets
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from icalendar import Calendar
from icalendar.prop import vDuration

from planner.cal.ical import build_event
from planner.cal.sync import wants_event
from planner.models import Item, ItemStatus
from planner.settings import STATE

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

TOKEN = f"{STATE}calendar_feed_token"  # his base: the feed's secret, absent while the feed is off
TOKEN_RE = "[A-Za-z0-9_-]{32}"  # what token_urlsafe(24) gives; the route takes nothing else
PAST = timedelta(days=60)  # a passed item stays this long in the feed; a series stays while it runs
MAX_EVENTS = 1500  # the newest ones; a calendar app chokes long before a planner gets there
REFRESH = "PT1H"  # a hint: iPhone and Yandex may honour it, Google polls on its own schedule (hours)
NAME = "daylik"

OFF_WORDS = frozenset({"off", "выкл", "отключи", "отключить", "стоп"})
NEW_WORDS = frozenset({"new", "новая", "сменить", "смени", "заново"})

NO_ADDRESS = "Календарь пока не дам: у бота нет постоянного адреса, ссылка бы сломалась. Напиши владельцу."
ONLY_PRIVATE = "Ссылка секретная — напиши /calendar мне в личку."
TURNED_OFF = "Отключил: старая ссылка больше не открывается. Включить снова — /calendar."
WAS_OFF = "Календарь и так выключен. Включить — /calendar."
# Steps follow the services' help pages; they are not verified on live accounts
GUIDE = (
    "Твой календарь: дела с датой, сроки и пары сами появятся в календаре телефона. "
    "Только чтение — правки, как и раньше, здесь, в чате.\n\n"
    "{url}\n\n"
    "iPhone: Настройки → (Приложения →) Календарь → Учётные записи → Добавить → Другое → "
    "Подписной календарь → вставь ссылку.\n"
    "Google: calendar.google.com с компьютера → «Другие календари» + → «Добавить по URL».\n"
    "Яндекс: calendar.yandex.ru → «Подписки» + → вставь ссылку.\n\n"
    "Обновляется не сразу: iPhone — как выставишь в «Загрузке данных», Google — раз в несколько часов.\n"
    "Названия дел увидит сервис календаря, как любые твои события там. Ссылка секретная: кто её знает, видит "
    "твои дела. Сменить — /calendar new, отключить — /calendar off.\n\n"
    "И наоборот: пришли сюда закрытую ссылку iCal своего календаря — покажу твои встречи в плане дня."
)


def new_token() -> str:
    return secrets.token_urlsafe(24)


async def token_of(ctx: AppContext) -> str | None:
    found = await ctx.kv.get(TOKEN)
    return found if isinstance(found, str) and found else None


def same(token: str, stored: str | None) -> bool:
    """The asked token against his, in constant time: the address is the only lock."""
    return stored is not None and hmac.compare_digest(stored.encode(), token.encode())


def feed_url(base: str, token: str) -> str:
    return f"{base.rstrip('/')}/cal/{token}.ics"


async def answer(ctx: AppContext, args: str, *, base: str, private: bool) -> str:
    """/calendar [new|off]: his link (made on the first ask), a new one, or none. `base` is the bot's permanent
    address (WEBAPP_URL); without it no link is given, since a subscription to a quick tunnel would die with it."""
    word = args.strip().lower()
    if word in OFF_WORDS:
        if await token_of(ctx) is None:
            return WAS_OFF
        await ctx.kv.set(TOKEN, None)
        return TURNED_OFF
    if not private:  # the token says nothing in a group, the guide neither: the link would stay in its history
        return ONLY_PRIVATE
    if not base:
        return NO_ADDRESS
    token = await token_of(ctx)
    if token is None or word in NEW_WORDS:
        token = new_token()
        await ctx.kv.set(TOKEN, token)
    return GUIDE.format(url=feed_url(base, token))


def kept(items: Iterable[Item], now: datetime) -> list[Item]:
    """What his calendar gets: what iCloud would (cal/sync.wants_event), minus what passed long ago. Over the cap the
    series stay (each is one event) and the oldest single items go."""
    since = now - PAST
    wanted = [i for i in items if wants_event(i) and i.start_at is not None]
    series = [i for i in wanted if i.meta.get("rrule")]
    single = [i for i in wanted if not i.meta.get("rrule") and i.start_at is not None and i.start_at >= since]
    room = max(MAX_EVENTS - len(series), 0)
    return series[:MAX_EVENTS] + (single[-room:] if room else [])


def build_feed(items: Iterable[Item], *, now: datetime, name: str = NAME) -> str:
    """One calendar of his events. The description is the item's own text only: no links into his chats, no topic."""
    cal = Calendar()
    cal.add("prodid", "-//planner-bot//RU")
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("method", "PUBLISH")
    cal.add("x-wr-calname", name)
    cal.add("refresh-interval", vDuration.from_ical(REFRESH), parameters={"VALUE": "DURATION"})
    cal.add("x-published-ttl", REFRESH)
    for item in kept(items, now):
        try:
            event = build_event(item, description=str(item.meta.get("description") or ""), now=now)
        except ValueError as exc:  # a broken rrule, skip or alarm: that item is left out, not the whole feed
            log.warning("feed: item %s left out (%s)", item.id, type(exc).__name__)
            continue
        cal.add_component(event)
    cal.add_missing_timezones()
    return cal.to_ical().decode("utf-8")


async def feed_text(ctx: AppContext) -> str:
    """His feed; the build runs off the loop the bot shares with the server (a full feed takes a few hundred ms)."""
    now, kinds = ctx.clock.now(), (ItemStatus.ACTIVE, ItemStatus.DONE)
    series = await ctx.items.query(statuses=kinds, undated=False, recurring=True)
    single = await ctx.items.query(statuses=kinds, start_from=now - PAST, recurring=False)
    return await asyncio.to_thread(build_feed, series + single, now=now)
