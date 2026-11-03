
from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from html import escape
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton

from planner.models import Item, ItemStatus
from planner.services import capture
from planner.services.chat_actions.base import _WORD_RE, Prepared, Proposed
from planner.services.chat_actions.done import _words, items_matched
from planner.text.dates import fmt_day, nearest_future, parse_date_input, weekday_index
from planner.text.ru import clip
from planner.topics import ALIASES, PLAN_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

# «в itmo», «это учёба», «без дедлайна»: a topic named after a marker (or alone), in any of its forms
UNDATED_RE = re.compile(r"\bбез\s+(?:даты|дедлайна|срока|дня)\b")
TOPIC_STEMS = {"учеб": "itmo", "итмо": "itmo", "универ": "itmo", "вуз": "itmo", "работ": "work", "зал": "gym",
               "спорт": "gym", "семья": "fam", "семью": "fam", "семье": "fam", "семейн": "fam"}  # «в семь»: a time
TOPIC_MARKERS = ("в", "во", "на", "это", "по")
MOVE_WORDS = 12  # a longer reply is a question for the model
THIS_RE = re.compile(r"\b(?:это|эт[уо]т|эту|его|её|ее|туда|сюда)\b", re.I)  # the deed just recorded
THIS_WINDOW = timedelta(hours=3)  # as the chat's history: an older receipt is not «это»


def _role(word: str) -> str | None:
    """The plan topic a word names: a role, an alias, or a form of «учёба», «работа», «зал», «семья»."""
    word = word.replace("ё", "е")
    role = ALIASES.get(word, word)
    if role in PLAN_ROLES:
        return role
    return next((r for stem, r in TOPIC_STEMS.items() if word.startswith(stem) and len(word) <= len(stem) + 2),
                None)


def move_asked(text: str) -> tuple[str | None, bool] | None:
    """A short reply that moves an item: (the topic or None, without a date), or None (not such a reply)."""
    low = text.lower().replace("ё", "е")
    words = _WORD_RE.findall(low)
    if not words or len(words) > MOVE_WORDS:
        return None
    undated = bool(UNDATED_RE.search(low))
    topic = next((r for prev, w in zip(["", *words], words, strict=False)
                  if (prev in TOPIC_MARKERS or len(words) == 1) and (r := _role(w))), None)
    return (topic, undated) if topic or undated else None


NUM_DAY_RE = re.compile(r"…"
                        r"…")
NAMED_DAYS = ("сегодня", "завтра", "послезавтра")
SET_DAY_RE = re.compile(r"…"
                        r"\s+на\s+(?P<day>.+)$")
MOVED_RE = re.compile(r"…")
DATE_TALK_RE = re.compile(r"…")
WHEN = "?"  # moved, the day not said yet
NO_DAY = "-"
ASK_KEY = "move_ask"  # the item «на какое число?» was asked about, for the next message
ASK_FILLERS = {"на", "давай", "его", "ее", "это", "перенеси", "поставь", "число", "числа", "…", "е", "ок", "в", "во"}


def _day_of_month(n: int, today: date) -> date | None:
    month = today.month if n >= today.day else today.month % 12 + 1
    return nearest_future(month, n, today) if 1 <= n <= 31 else None


def parse_day(text: str, today: date) -> date | None:
    t = " ".join(text.lower().replace("ё", "е").split()).removeprefix("на ")
    m = re.fullmatch(r"…", t)
    if m:
        return _day_of_month(int(m[1]), today)
    return parse_date_input(t, today)


def day_in(text: str, today: date) -> date | None:
    low = text.lower().replace("ё", "е")
    for m in NUM_DAY_RE.finditer(low):
        if (day := parse_day(m[0], today)) is not None:
            return day
    for w in _WORD_RE.findall(low):
        if w in NAMED_DAYS or weekday_index(w) is not None:
            return parse_date_input(w, today)
    return None


def _day_word(head: str) -> str | None:
    low = head.lower().replace("ё", "е")
    if "?" in low or re.search(r"\bкогда\b", low):
        return WHEN
    m = NUM_DAY_RE.search(low)
    if m and parse_day(m[0], date(2026, 1, 5)) is not None:
        return m[0].strip().replace(" ", "_")
    return next((w for w in _WORD_RE.findall(low) if w in NAMED_DAYS or weekday_index(w) is not None), None)


def where(topic: str | None, undated: bool, day: date | None = None) -> str:
    return ", ".join([*([f"в {topic}"] if topic else []), *([f"на {fmt_day(day)}"] if day else []),
                      *(["без даты"] if undated else [])])


def _move_arg(arg: str) -> tuple[str | None, bool, str, str]:
    parts = arg.split(" ", 3)
    topic, undated = parts[0], parts[1]
    day, rest = (NO_DAY, parts[2]) if len(parts) == 3 else (parts[2], parts[3])
    return (None if topic == "-" else topic), undated == "1", day, rest


def moves(item: Item, topic: str | None, undated: bool, day: date | None = None, current: date | None = None
          ) -> bool:
    """The move changes something: another topic, a date to take off, another day (current: the item's own)."""
    return (bool(topic and topic != item.topic) or (undated and item.start_at is not None)
            or (day is not None and day != current))


async def move(ctx: AppContext, item_id: int, topic: str | None, undated: bool, day: date | None = None) -> Item:
    """The item in another plan topic, on another day and/or without a date; a deed from the chat records there
    from now on."""
    saved = await ctx.actions.move(item_id, topic=topic, undated=undated, day=day)
    if topic:
        await capture.follow_move(ctx, saved)
    return saved


def _local_day(ctx: AppContext, item: Item) -> date | None:
    return ctx.clock.local(item.start_at).date() if item.start_at else None


async def _ask_when(ctx: AppContext, item: Item, topic: str | None) -> str:
    """«На какое число перенести …?»; the next message that is only a day answers it (date_answer)."""
    await ctx.kv.set(ASK_KEY, {"id": item.id, "topic": topic, "at": ctx.clock.now().isoformat()})
    return (f"<b>На какое число</b> перенести {capture.line(ctx, item, topic=False)} · {escape(item.topic or '')}? "
            "Напиши день: «на 27.10», «на пт».")


def _proposal(ctx: AppContext, item: Item, topic: str | None, undated: bool, day: date | None
              ) -> tuple[str, Proposed]:
    title = capture.line(ctx, item, topic=False)
    question = f"<b>Перенести?</b> {title} · {escape(item.topic or '')} → {escape(where(topic, undated, day))}"
    return question, Proposed("move", f"{topic or '-'} {int(undated)} {day.isoformat() if day else NO_DAY} {item.id}")


async def move_question(ctx: AppContext, p: Proposed, question: str = "") -> tuple[str, Proposed | None]:
    topic, undated, word, words = _move_arg(p.arg)
    today = ctx.clock.today()
    day = parse_day(word.replace("_", " "), today) if word not in (NO_DAY, WHEN) else None
    if word == NO_DAY and not undated and (m := SET_DAY_RE.search(question.lower().replace("ё", "е"))):
        day = day_in(m["day"], today)
    found = await items_matched(ctx, words)
    if not found and THIS_RE.search(question):
        found = await capture.last_recorded(ctx, since=ctx.clock.now() - THIS_WINDOW)
    if not found:
        return (f"Не нашёл в плане «{escape(words)}». Напиши, как дело названо в плане, или ответь на его "
                "…"), None
    if day is not None or word == WHEN:
        found = sorted(found, key=lambda i: i.start_at is None)
    if word == WHEN:
        return await _ask_when(ctx, found[0], topic), None
    item = next((i for i in found if moves(i, topic, undated, day, _local_day(ctx, i))), found[0])
    if not moves(item, topic, undated, day, _local_day(ctx, item)):
        if day is None and not undated and DATE_TALK_RE.search(question.lower()):
            return await _ask_when(ctx, item, topic), None
        return f"Уже так: {capture.line(ctx, item, topic=False)} · {escape(item.topic or '')}", None
    return _proposal(ctx, item, topic, undated, day)


async def date_answer(ctx: AppContext, text: str) -> tuple[str, Proposed | None] | None:
    asked = await ctx.kv.get(ASK_KEY)
    if not isinstance(asked, dict) or ctx.clock.now() - _at(asked.get("at")) > THIS_WINDOW:
        return None
    today = ctx.clock.today()
    low = text.lower().replace("ё", "е")
    day = day_in(low, today)
    rest = [w for w in _WORD_RE.findall(NUM_DAY_RE.sub(" ", low))
            if w not in ASK_FILLERS and w not in NAMED_DAYS and weekday_index(w) is None]
    await ctx.kv.set(ASK_KEY, None)
    if day is None or rest:
        return None
    item = await ctx.items.get(int(asked["id"]))
    if item is None or item.status != ItemStatus.ACTIVE:
        return None
    topic = asked.get("topic")
    if not moves(item, topic, False, day, _local_day(ctx, item)):
        return f"Уже так: {capture.line(ctx, item, topic=False)} · {escape(item.topic or '')}", None
    return _proposal(ctx, item, topic, False, day)


def _at(raw: object) -> datetime:
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


async def moved_news(ctx: AppContext, question: str) -> Proposed | None:
    low = question.lower().replace("ё", "е")
    if not MOVED_RE.search(low):
        return None
    m = SET_DAY_RE.search(low)
    said = _day_word(m["day"]) if m else None
    plain = SET_DAY_RE.sub(" ", low) if m else low
    words = " ".join(w for w in _words(MOVED_RE.sub(" ", NUM_DAY_RE.sub(" ", plain)))
                     if w not in ASK_FILLERS and not THIS_RE.fullmatch(w))
    if not words or not await items_matched(ctx, words):
        return None
    return Proposed("move", f"- 0 {said or WHEN} {words[:120]}")


async def move_button(ctx: AppContext, item: Item, topic: str) -> InlineKeyboardButton:
    """«➡️ в itmo» under a receipt whose news matched an item of another topic: pressed, it moves it (no «Нет»)."""
    action_id = await ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, ?)",
                                     ("move", f"{topic} 0 {NO_DAY} {item.id}", ctx.clock.now().isoformat()))
    title = clip(item.title, 24, squash=True)
    return InlineKeyboardButton(text=f"➡️ «{title}» в {topic}", callback_data=f"ia:{action_id}:y")


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    asked, proposed = await move_question(ctx, p, question)
    return Prepared(asked) if proposed is None else Prepared(proposed=proposed, closing=asked)


async def apply(ctx: AppContext, p: Proposed) -> str:
    topic, undated, word, item_id = _move_arg(p.arg)
    day = date.fromisoformat(word) if word != NO_DAY else None
    item = await ctx.items.get(int(item_id))
    if item is None or item.status != ItemStatus.ACTIVE:
        return "<i>уже закрыто</i>"
    await move(ctx, int(item_id), topic, undated, day)
    return f"✅ <i>перенёс: {escape(where(topic, undated, day))}</i>"
