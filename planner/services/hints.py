"""Hints by occasion: one line riding on a message the bot
sends anyway (a receipt, an answer, a morning), never a message of its own, so the push limit and the quiet hours
stay as they were. Each record shows once in a person's life (its «state:» key in his own base), at most one a day and
three a week, and none at all with the setting `hints` off. Features add their records to ctx.discover in on_startup.

The core's own records are a guest's first day: one line under his first
receipt, one under his first answer, one on his first empty morning; never the host's, and outside the limit, since
they teach the first steps rather than a feature. The core's occasion record is the reminder: a timed item
today or tomorrow and no reminder yet; a feature's may carry one button that does the whole job («Следить»)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton

from planner.models import Item, ItemType

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

FIRST_RECEIPT = ("<i>Понял не так — жми «Не то», запись исчезнет. Пиши как удобно, своими словами, хоть пачкой "
                 "сообщений.</i>")
# about his deeds and deadlines, never classes: a guest may be no student
FIRST_ANSWER = "<i>Спрашивать можно и про дела и дедлайны: «что завтра?», «какие дедлайны на неделе?»</i>"
# a guest's first undated deed: the truth that it never comes back by itself (no reminder is promised or added for an
# undated deed), and the reply that dates it; both examples are read by capture_edits
UNDATED = ("<i>Без срока сам не напомню. Ответь на это сообщение «в пятницу» или «завтра» — верну "
           "вовремя.</i>")
# a guest's first empty scheduled morning, one line; plain, no italics. Empty may still
# mean undated deeds (never in a morning), so it says what a morning holds rather than «в плане пусто»
EMPTY_MORNING = "Утро: на сегодня ничего со сроком. Напиши дело с датой — пришлю его в утре."
# kv days shared by the access welcome and the morning job (core and a feature meet only through these keys)
MORNING_EMPTY_DAY = "state:morning_empty_day"  # the day (ISO) a scheduled morning found the plan empty
WELCOMED_DAY = "state:welcomed_day"  # the day (ISO) of his «Согласен»: his first morning is the welcome's, not a hint's

SHOWN = "state:hint_last"  # the days (ISO) a limited hint showed, the last week's only
PER_DAY, PER_WEEK = 1, 3
USED = "used"  # a record's key once he uses the feature: its hint never shows
REMIND_HINT = "<i>Нужен пинг ровно в срок — допиши «напомни в 18:00 …».</i>"
REMIND_LABEL = "«напомни в 18:00 …» — пинг ровно в срок"
# «что ты умеешь?»: the whole message is the question, so a plan line that merely holds the words is not
WHAT_I_CAN = re.compile(r"^\s*(?:а\s+)?(?:что\s+(?:ты\s+)?(?:умеешь|можешь)(?:\s+делать)?|как\s+(?:с\s+)?тобой\s+"
                        r"пользоваться)\s*[?!.)]*\s*$", re.I)
NOT_TRIED = "Ещё не пробовал:"
NOT_TRIED_MAX = 3
# the next-step button: repeats while pressed, three unpressed in a row → silent 30 days
OFFER_DAY = "state:offer_day"  # [day ISO, offers that day]: at most OFFERS_PER_DAY messages with one
OFFERS_PER_DAY, OFFER_MISSES, OFFER_QUIET = 5, 3, timedelta(days=30)
REMIND_DAY, REMIND_30 = "⏰ Напомнить за день", "⏰ За 30 мин"
REMIND_AT = time(10)  # the day before the deadline, at the hour a reminder without a time gets
PAIRS_WEEK, ALL_DEADLINES, SEARCH_HISTORY = "📅 Пары недели", "📌 Все сроки", "🔎 Искать в истории"
COMMAND = "oc:"  # a command button's press: oc:pairs, oc:dd (features/study), oc:q (the core's /q)
LAST_TIME = re.compile(r"\bкогда\s+(?:я\s+)?(?:в\s+)?последний\s+раз\b", re.I)


@dataclass(frozen=True)
class Occasion:
    """What the message the hint rides on is about, for a record's trigger: his words, the items a receipt shows
    and the message's kind (text, photo, doc…)."""

    text: str = ""
    items: tuple[Item, ...] = ()
    kind: str = "text"


@dataclass(frozen=True)
class Discover:
    """One hint: `key` is its «state:» flag in his base, `where` the message it rides on («receipt», «answer»,
    «morning», «empty_morning»), `trigger` the occasion caught by code (none: any message there)."""

    key: str
    text: str
    where: str
    trigger: Callable[[AppContext, Occasion], Awaitable[bool]] | None = None
    first_day: bool = False  # a guest's first steps: never the host's, outside the day's and the week's limit
    guests: bool = False  # a guest's only (never the host's), within the limit
    # the one button that does the whole job («Следить»), made once the hint is chosen; None: the line alone
    button: Callable[[AppContext, Occasion], Awaitable[InlineKeyboardButton | None]] | None = None
    # «Ещё не пробовал»: the entry's words (none: not listed) and the cheap check of his base that he has tried it
    label: str = ""
    tried: Callable[[AppContext], Awaitable[bool]] | None = None
    # a next-step button: no once key, `key` holds its fading; `button` is the whole offer, `text` stays ""
    repeat: bool = False


async def _undated_deed(_ctx: AppContext, event: Occasion) -> bool:
    """A receipt of exactly one deed, without a date (a note is no deed: it is never due). Only then can the reply
    the line asks for date it: under several items a reply changes none (capture_edits MANY_HINT)."""
    return len(event.items) == 1 and event.items[0].start_at is None and event.items[0].type != ItemType.NOTE


# one line a message, in this order: the undated truth goes first, «Не то» waits for the next receipt
FIRST_DAY = (Discover("state:hint_undated", UNDATED, "receipt", trigger=_undated_deed, first_day=True),
             Discover("state:hint_receipt", FIRST_RECEIPT, "receipt", first_day=True),
             Discover("state:hint_answer", FIRST_ANSWER, "answer", first_day=True),
             Discover("state:hint_empty_morning", EMPTY_MORNING, "empty_morning", first_day=True))


async def _timed_unreminded(ctx: AppContext, event: Occasion) -> bool:
    """A receipt's item with a time today or tomorrow, and he has never had a reminder."""
    today = ctx.clock.today()
    if not any(i.start_at is not None and not i.all_day
               and ctx.clock.local(i.start_at).date() in (today, today + timedelta(days=1)) for i in event.items):
        return False
    return not await ctx.db.fetchval("SELECT 1 FROM reminders LIMIT 1")


async def _has_reminders(ctx: AppContext) -> bool:
    return bool(await ctx.db.fetchval("SELECT 1 FROM reminders LIMIT 1"))


def offer_due(ctx: AppContext, kind: str, item: Item) -> datetime | None:
    """When the button's reminder rings: «d» 10:00 the day before a deadline two or more days off, «h» 30 minutes
    before a timed item today or tomorrow; None for any other item (an undated deed never)."""
    if item.start_at is None:
        return None
    now, today, start = ctx.clock.now(), ctx.clock.today(), ctx.clock.local(item.start_at)
    if kind == "d":
        if item.type != ItemType.DEADLINE or (start.date() - today).days < 2:
            return None
        due = datetime.combine(start.date() - timedelta(days=1), REMIND_AT, tzinfo=start.tzinfo)
    elif kind == "h":
        if item.all_day or start.date() not in (today, today + timedelta(days=1)):
            return None
        due = start - timedelta(minutes=30)
    else:
        return None
    return due if due > now else None


async def pending_for(ctx: AppContext, item_id: int) -> bool:
    """The item already has an unsent reminder of its own: one set by its button, never one that only shares the
    title."""
    return bool(await ctx.db.fetchval("SELECT 1 FROM reminders WHERE sent = 0 AND item_id = ? LIMIT 1", (item_id,)))


def _offer_button(kind: str, label: str) -> Callable[[AppContext, Occasion], Awaitable[InlineKeyboardButton | None]]:
    async def make(ctx: AppContext, event: Occasion) -> InlineKeyboardButton | None:
        for item in event.items:
            if item.id is not None and offer_due(ctx, kind, item) is not None and not await pending_for(ctx, item.id):
                return InlineKeyboardButton(text=label, callback_data=f"of:{item.id}:{kind}")
        return None
    return make


COMMAND_KEYS: dict[str, str] = {}  # «oc:<command>» -> its record's key, so an unshown button can be given back


def command_offer(key: str, label: str, command: str,
                  asks: Callable[[AppContext, Occasion], Awaitable[bool]]) -> Discover:
    """A next-step button under the model's answer whose press answers with a command's output:
    «oc:<command>» when `asks` (code, never the model) reads the question as one that command answers."""
    async def make(ctx: AppContext, event: Occasion) -> InlineKeyboardButton | None:
        return InlineKeyboardButton(text=label, callback_data=f"{COMMAND}{command}") if await asks(ctx, event) else None
    COMMAND_KEYS[f"{COMMAND}{command}"] = key
    return Discover(key, "", "answer", repeat=True, button=make)


async def _asks_history(ctx: AppContext, event: Occasion) -> bool:
    """The owner's «когда я последний раз …», with his history tools on."""
    return ctx.runs_instance and LAST_TIME.search(event.text) is not None and bool(await ctx.kv.get("history_tools"))


OFFER_KEYS = {"d": "state:offer:remind_day", "h": "state:offer:remind_30"}
HISTORY_KEY = "state:offer:history"
CORE = (Discover("state:hint:remind", REMIND_HINT, "receipt", trigger=_timed_unreminded, label=REMIND_LABEL,
                 tried=_has_reminders),
        Discover(OFFER_KEYS["d"], "", "receipt", repeat=True, button=_offer_button("d", REMIND_DAY)),
        Discover(OFFER_KEYS["h"], "", "receipt", repeat=True, button=_offer_button("h", REMIND_30)),
        command_offer(HISTORY_KEY, SEARCH_HISTORY, "q", _asks_history))


def _week(days: object, today: date) -> list[str]:
    since = (today - timedelta(days=6)).isoformat()
    return [d for d in days if isinstance(d, str) and d >= since] if isinstance(days, list) else []


def _lock(ctx: AppContext) -> asyncio.Lock:
    """One person's hints, one at a time: two messages handled at once never both find a hint unshown."""
    return ctx.extras.setdefault("hints.lock", asyncio.Lock())


async def offer(ctx: AppContext, where: str, event: Occasion) -> str:
    """The hint line for the message being sent at `where` (bare, the caller adds it), or "" when none is due."""
    return (await hint(ctx, where, event))[0]


async def hint(ctx: AppContext, where: str, event: Occasion) -> tuple[str, InlineKeyboardButton | None]:
    """offer() with the record's button, for a message that can carry one (a receipt)."""
    async with _lock(ctx):
        record = await _pick(ctx, where, event)
        if record is None:
            return "", await _offer(ctx, where, event)
        try:
            button = await record.button(ctx, event) if record.button is not None else None
        except Exception:  # the line alone, as without a button
            log.exception("hint %s: the button failed", record.key)
            button = None
        return record.text, button


async def _pick(ctx: AppContext, where: str, event: Occasion) -> Discover | None:
    if not await ctx.kv.get("hints"):
        return None
    today = ctx.clock.today()
    shown = _week(await ctx.kv.get(SHOWN), today)
    limited = shown.count(today.isoformat()) >= PER_DAY or len(shown) >= PER_WEEK
    for record in ctx.discover:
        if (record.repeat or record.where != where or ((record.first_day or record.guests) and ctx.runs_instance)
                or (limited and not record.first_day)):
            continue
        if await ctx.kv.get(record.key):  # shown (a day, or True in an older base) or used
            continue
        try:
            if record.trigger is not None and not await record.trigger(ctx, event):
                continue
        except Exception:  # a hint is a bonus: the message it rides on goes out anyway
            log.exception("hint %s: the trigger failed", record.key)
            continue
        await ctx.kv.set(record.key, today.isoformat())
        if not record.first_day:
            await ctx.kv.set(SHOWN, [*shown, today.isoformat()])
        return record
    return None


async def _offer(ctx: AppContext, where: str, event: Occasion) -> InlineKeyboardButton | None:
    """The one next-step button for the message, within the day's ceiling and each record's fading (under the lock)."""
    if not await ctx.kv.get("hints"):
        return None
    today = ctx.clock.today().isoformat()
    day = await ctx.kv.get(OFFER_DAY)
    count = day[1] if isinstance(day, list) and len(day) == 2 and day[0] == today else 0
    if count >= OFFERS_PER_DAY:
        return None
    for record in ctx.discover:
        if not record.repeat or record.where != where or record.button is None:
            continue
        state = await ctx.kv.get(record.key)
        misses, quiet = (state.get("misses", 0), state.get("quiet")) if isinstance(state, dict) else (0, None)
        if quiet is not None:
            if ctx.clock.today() < date.fromisoformat(quiet) + OFFER_QUIET:
                continue
            misses = 0  # the 30 days passed: three tries again
        try:
            button = await record.button(ctx, event)
        except Exception:  # a button is a bonus: the message goes out anyway
            log.exception("offer %s: the button failed", record.key)
            continue
        if button is None:
            continue
        misses += 1
        await ctx.kv.set(record.key, {"misses": misses, "quiet": today if misses >= OFFER_MISSES else None})
        await ctx.kv.set(OFFER_DAY, [today, count + 1])
        return button
    return None


async def give_back(ctx: AppContext, button: InlineKeyboardButton | None, line: str = "") -> None:
    """The receipt carrying a next-step button never went out: its day slot and its miss are his again (a hint's own
    button, neither «of:» nor «oc:», spends nothing); a once-hint `line` it carried is his again too."""
    if line:
        key = next((d.key for d in ctx.discover if not d.repeat and d.text == line), None)
        if key is not None:
            await take_back(ctx, key)
    data = (button.callback_data or "") if button is not None else ""
    key = OFFER_KEYS.get(data.rsplit(":", 1)[-1]) if data.startswith("of:") else COMMAND_KEYS.get(data)
    if key is None:
        return
    async with _lock(ctx):
        today = ctx.clock.today().isoformat()
        day = await ctx.kv.get(OFFER_DAY)
        if isinstance(day, list) and len(day) == 2 and day[0] == today and day[1] > 0:
            await ctx.kv.set(OFFER_DAY, [today, day[1] - 1])
        state = await ctx.kv.get(key)
        if isinstance(state, dict) and state.get("misses", 0) > 0:
            misses = state["misses"] - 1  # the quiet this miss began ends with it
            await ctx.kv.set(key, {"misses": misses, "quiet": state.get("quiet") if misses >= OFFER_MISSES else None})


async def pressed(ctx: AppContext, key: str) -> None:
    """He pressed a next-step button: its count of unpressed ones starts again."""
    async with _lock(ctx):
        await ctx.kv.set(key, {"misses": 0, "quiet": None})


async def used(ctx: AppContext, key: str) -> None:
    """He uses the feature: its hint never shows (an already shown one stays shown)."""
    if not await ctx.kv.get(key):
        await ctx.kv.set(key, USED)


async def take_back(ctx: AppContext, key: str) -> None:
    """The message the hint rode on never went out: the hint is his again and not counted for the day (a first day's
    hint never was, so the day's limited one stays counted)."""
    async with _lock(ctx):  # the same lock as hint(): neither overwrites the other's SHOWN
        await _take_back(ctx, key)


async def _take_back(ctx: AppContext, key: str) -> None:
    day = await ctx.kv.get(key)
    await ctx.kv.set(key, False)
    if any(d.first_day for d in ctx.discover if d.key == key):
        return
    shown = await ctx.kv.get(SHOWN)
    if isinstance(day, str) and isinstance(shown, list) and day in shown:
        shown.remove(day)
        await ctx.kv.set(SHOWN, shown)


def asks_what_i_can(text: str) -> bool:
    """«что ты умеешь?», «как тобой пользоваться?» as the whole message: code answers it, no model."""
    return WHAT_I_CAN.match(text) is not None


async def not_tried(ctx: AppContext) -> list[str]:
    """Up to three entries of his own records he has not used yet, in their order; the same for /help."""
    found: list[str] = []
    for record in ctx.discover:
        if not record.label or record.first_day or (record.guests and ctx.runs_instance):
            continue
        if await ctx.kv.get(record.key) == USED:
            continue
        try:
            if record.tried is not None and await record.tried(ctx):
                continue
        except Exception:  # the entry is a bonus: the map goes out anyway
            log.exception("hint %s: the tried check failed", record.key)
            continue
        found.append(record.label)
        if len(found) == NOT_TRIED_MAX:
            break
    return found


async def not_tried_block(ctx: AppContext) -> str:
    """The block under the map of «что умеешь» and /help (plain text, the caller escapes); "" when all is tried."""
    labels = await not_tried(ctx)
    return "\n\n" + "\n".join([NOT_TRIED, *(f"• {label}" for label in labels)]) if labels else ""
