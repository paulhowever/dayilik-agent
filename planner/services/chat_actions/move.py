"""«перенеси X в itmo», «без дедлайна», «клк перенесли на 27.10»: an item to another plan topic, another day or
without its date. «перенесли» without a day asks «на какое число?», and the next message that is only a day
answers it, so news of a move never becomes an undated twin."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from html import escape
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton

from planner.models import Item, ItemStatus
from planner.services import capture
from planner.services.chat_actions.base import _WORD_RE, Prepared, Proposed
from planner.services.chat_actions.done import _score, _words, items_matched, numbers_missed
from planner.text.dates import fmt_day, month_index, parse_date_input, weekday_index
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
# Another person asks to move a deed to a topic his chat does not have (ctx.plan_roles): what he has instead
NO_TOPIC = "Тем у тебя нет: все дела в одном плане. Снять дату — ответь «без даты»."
NO_SUCH_TOPIC = "Такой темы у тебя нет: кроме общего плана — только {roles}. Снять дату — ответь «без даты»."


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


# A day as he or the model says it: «27.10», «27 октября», «27е», «27-го», «27 число», «на 27» — never a time
# («15:30»), an amount («2 часа», «1.5 часа») or a part of a longer number.
_NUM_RE = re.compile(r"(?<![\d:.,])(\d{1,2})(?:\.(\d{1,2})(?:\.(\d{2,4}))?)?(?![\d:.,])"
                     r"(?:\s*-?\s*(е|го|ое|ого)\b)?(?:\s+([а-я]+))?")
_UNITS_RE = re.compile(r"час|мин|сек|раз|дн|ден|недел|мес|год|лет|руб|шт|пар|чел|балл|км|кг|процент")
_ON_RE = re.compile(r"(?:^|\s)на\s*$")
NAMED_DAYS = ("сегодня", "завтра", "послезавтра")
# a day to move to, said in his own request: «поставь его на 27е», «перенесли клк на пт», «с 20 на 27»
MOVE_VERB_RE = re.compile(r"\b(?:постав|перенес|перенос|сдвин|передвин|перекин|двин)\w*")
SET_DAY_RE = re.compile(MOVE_VERB_RE.pattern + r"(?:\s+\S+){0,4}?"
                        r"\s+на\s+(?P<day>.+)$")
# news that something of the plan moved: «перенесли», «перенесён», «перенос», not his own «перенёс сайт» (a deed)
# or «перенесу» (a promise)
MOVED_RE = re.compile(r"\b(?:перенесли|перенесен\w*|перенос|сдвинули|сдвинут\w*|передвинули|отложили)\b")
DATE_TALK_RE = re.compile(r"\bчисл|\bдат[аыуе]?\b|\bнедел")  # with a day in it: «Уже так» is no answer
WHEN = "?"  # moved, the day not said yet
NO_DAY = "-"
ASK_KEY = "state:move_ask"  # the item «на какое число?» was asked about, for the next message
ASK_FILLERS = {"на", "давай", "его", "ее", "это", "перенеси", "поставь", "число", "числа", "ок", "в", "во"}


def _day_of_month(n: int, today: date) -> date | None:
    """«27е»: the nearest 27th that is not in the past (a month without a 31st is skipped)."""
    if not 1 <= n <= 31:
        return None
    for k in range(13):
        year, month = divmod(today.month - 1 + k, 12)
        try:
            day = date(today.year + year, month + 1, n)
        except ValueError:
            continue
        if day >= today:
            return day
    return None


def _num_day(m: re.Match[str], low: str, today: date) -> tuple[date | None, int]:
    """The day one number match names (or None) and where its words end."""
    d, mo, year, suffix, word = m.groups()
    unit = bool(word and _UNITS_RE.match(word))
    if mo:
        end = m.end(3) if year else m.end(2)
        return (None if unit else parse_date_input(low[m.start():end], today)), end
    if word and month_index(word) is not None:
        return parse_date_input(f"{d} {word}", today), m.end(5)
    if word and word.startswith("числ"):
        return _day_of_month(int(d), today), m.end(5)
    if suffix and not unit:
        return _day_of_month(int(d), today), m.end(4)
    if not word and _ON_RE.search(low[:m.start()]):  # «на 27»
        return _day_of_month(int(d), today), m.end(1)
    return None, m.end()


def day_spans(text: str, today: date) -> list[tuple[date, int, int]]:
    """The days named in text, by code, in order: (day, start, end) in its lowercase «е» form."""
    low = text.lower().replace("ё", "е")
    found = []
    for m in _NUM_RE.finditer(low):
        day, end = _num_day(m, low, today)
        if day is not None:
            found.append((day, m.start(), end))
    for m in re.finditer(r"[а-я]+", low):
        if m[0] in NAMED_DAYS or weekday_index(m[0]) is not None:
            day = parse_date_input(m[0], today, ahead=True)  # a day moved to: «на пятницу» on a Friday is next
            if day is not None:
                found.append((day, m.start(), m.end()))
    return sorted(found, key=lambda f: f[1])


def parse_day(text: str, today: date) -> date | None:
    """The first day in text: the model's «27.10», «27 октября», «пт», a stored «27е_число»."""
    spans = day_spans(text.replace("_", " "), today)
    return spans[0][0] if spans else None


def target_day(text: str, today: date) -> tuple[date, int, int] | None:
    """The day he moves something to: right after «на» that follows a verb of moving (not «висит на 10 число»)."""
    low = text.lower().replace("ё", "е")
    m = SET_DAY_RE.search(low)
    if m is None:
        return None
    start = m.start("day")
    first = next((f for f in day_spans(m["day"], today) if f[1] == 0), None)
    return (first[0], start + first[1], start + first[2]) if first else None


def _day_word(head: str) -> str | None:
    """The day of the model's head («на 27.10», «itmo на пт», «на ?»): «?» (not said), the day's text with «_» for
    spaces (read again in prepare, with that day's today), or None."""
    low = head.lower().replace("ё", "е")
    if "?" in low or re.search(r"\bкогда\b", low):
        return WHEN
    spans = day_spans(low, date.today())  # only the text is kept: any today finds the same words
    return low[spans[0][1]:spans[0][2]].replace(" ", "_") if spans else None


def _cut(low: str, spans: list[tuple[int, int]]) -> str:
    for start, end in sorted(spans, reverse=True):
        low = low[:start] + " " + low[end:]
    return low


def where(topic: str | None, undated: bool, day: date | None = None) -> str:
    """«в itmo», «без даты», «на вт, 27 окт», «в itmo, без даты»."""
    return ", ".join([*([f"в {topic}"] if topic else []), *([f"на {fmt_day(day)}"] if day else []),
                      *(["без даты"] if undated else [])])


def _move_arg(arg: str) -> tuple[str | None, bool, str, str]:
    """(topic, undated, the day's word or «-» / «?», the words or the id). An older row without the day has
    three parts: «itmo 0 <id>»."""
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


async def _ask_when(ctx: AppContext, item: Item, topic: str | None, roles: tuple[str, ...]) -> str:
    """«На какое число перенести …?»; the next message that is only a day answers it (date_answer)."""
    await ctx.kv.set(ASK_KEY, {"id": item.id, "topic": topic, "at": ctx.clock.now().isoformat()})
    return (f"<b>На какое число</b> перенести {capture.line(ctx, item, topic=False)}{_lies(ctx, item, roles)}? "
            "Напиши день: «на 27.10», «на пт».")


def _proposal(ctx: AppContext, item: Item, topic: str | None, undated: bool, day: date | None,
              roles: tuple[str, ...]) -> tuple[str, Proposed]:
    title = capture.line(ctx, item, topic=False)
    question = f"<b>Перенести?</b> {title}{_lies(ctx, item, roles)} → {escape(where(topic, undated, day))}"
    return question, Proposed("move", f"{topic or '-'} {int(undated)} {day.isoformat() if day else NO_DAY} {item.id}")


async def move_question(ctx: AppContext, p: Proposed, question: str = "") -> tuple[str, Proposed | None]:
    """«Перенести? …» for the item the model's words name — or, when he says «это», «туда» and they name none,
    the item of the last receipt (the model retells it in its own words) — or what to say instead. A day the
    model left out is taken from his own «поставь на 27е»; a move to a day prefers the items that have one."""
    topic, undated, word, words = _move_arg(p.arg)
    today = ctx.clock.today()
    day = parse_day(word, today) if word not in (NO_DAY, WHEN) else None
    if word == NO_DAY and not undated and (said := target_day(question, today)) is not None:
        day = said[0]
    roles = await ctx.plan_roles()
    if topic is not None and topic not in roles:  # another person's chat: a topic he does not have is no move
        if not undated and day is None and word != WHEN:
            return await no_topic(ctx), None
        topic = None  # the date off or the day he said still holds
    found = await items_matched(ctx, words)
    if not found and THIS_RE.search(question):
        found = await capture.last_recorded(ctx, since=ctx.clock.now() - THIS_WINDOW)
    if not found:
        others = [r for r in roles if r != capture.DEFAULT_ROLE]
        reply = (f"«в {others[0]}» / " if others else "") + "«без даты»"  # the owner's: «в itmo» / «без даты»
        return (f"Не нашёл в плане «{escape(words)}». Напиши, как дело названо в плане, или ответь на его "
                f"квитанцию {reply}."), None
    if day is not None or word == WHEN:  # of equally good matches the dated one, not its undated twin
        wanted = _words(words)
        found = sorted(found, key=lambda i: (-_score(wanted, i.title, said=words), numbers_missed(words, i.title),
                                             i.start_at is None))
    item = found[0]
    if word == WHEN:
        return await _ask_when(ctx, item, topic, roles), None
    if not moves(item, topic, undated, day, _local_day(ctx, item)):
        low = question.lower().replace("ё", "е")
        if day is None and not undated and (DATE_TALK_RE.search(low) or day_spans(low, today)):
            return await _ask_when(ctx, item, topic, roles), None  # about a day it can't read: never «Уже так»
        return f"Уже так: {capture.line(ctx, item, topic=False)}{_lies(ctx, item, roles)}", None
    return _proposal(ctx, item, topic, undated, day, roles)


async def date_answer(ctx: AppContext, text: str) -> tuple[str, Proposed | None] | None:
    """«на 27е» right after «на какое число?»: the move of that item, with no model; None — not such an answer.
    Any next message ends the question (services/chat calls this first)."""
    asked = await ctx.kv.get(ASK_KEY)
    if not isinstance(asked, dict):
        return None
    await ctx.kv.set(ASK_KEY, None)
    if ctx.clock.now() - _at(asked.get("at")) > THIS_WINDOW:
        return None
    today = ctx.clock.today()
    low = text.lower().replace("ё", "е")
    spans = day_spans(low, today)
    rest = [w for w in _WORD_RE.findall(_cut(low, [(s, e) for _, s, e in spans])) if w not in ASK_FILLERS]
    if not spans or rest:
        return None
    item = await ctx.items.get(int(asked["id"]))
    if item is None or item.status != ItemStatus.ACTIVE:
        return None
    topic, day = asked.get("topic"), spans[0][0]
    roles = await ctx.plan_roles()
    if not moves(item, topic, False, day, _local_day(ctx, item)):
        return f"Уже так: {capture.line(ctx, item, topic=False)}{_lies(ctx, item, roles)}", None
    return _proposal(ctx, item, topic, False, day, roles)


async def end_ask(ctx: AppContext) -> None:
    """A message that answers something else (a reply to a receipt, a card): «на какое число?» is over."""
    if await ctx.kv.get(ASK_KEY) is not None:
        await ctx.kv.set(ASK_KEY, None)


def _at(raw: object) -> datetime:
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


async def moved_news(ctx: AppContext, question: str, lines: str) -> Proposed | None:
    """«клк по матану перенесли»: news that an item of the plan moved is that item's move, not a new item (the
    model takes it for news); None — no such item, no move word, or more news than this one line."""
    low = question.lower().replace("ё", "е")
    if not MOVED_RE.search(low) or len(lines.splitlines()) > 1:
        return None
    today = ctx.clock.today()
    said = target_day(low, today)
    plain = MOVED_RE.sub(" ", _cut(low, [(s, e) for _, s, e in day_spans(low, today)]))
    words = " ".join(w for w in _WORD_RE.findall(plain) if w not in ASK_FILLERS and not THIS_RE.fullmatch(w))
    if not words or not await items_matched(ctx, words):
        return None
    word = low[said[1]:said[2]].replace(" ", "_") if said else WHEN
    return Proposed("move", f"- 0 {word} {words[:120]}")

def _lies(ctx: AppContext, item: Item, roles: tuple[str, ...]) -> str:
    """« · itmo» after a title: the topic the item lies in. Another person's is said only among his own roles, and
    only when he has more than summary (his chat has no topics to speak of)."""
    if ctx.forum:
        return f" · {escape(item.topic or '')}"
    return f" · {escape(item.topic)}" if len(roles) > 1 and item.topic in roles else ""


async def no_topic(ctx: AppContext) -> str:
    """A move to a topic another person does not have: what he has instead (summary alone: no topics at all)."""
    roles = await ctx.plan_roles()
    if len(roles) <= 1:
        return NO_TOPIC
    named = [f"{r} ({capture.PERSON_MEANING[r].split(':')[0]})" if r in capture.PERSON_MEANING else r
             for r in roles if r != capture.DEFAULT_ROLE]  # his summary is the plan itself: «itmo (учёба группы)»
    return NO_SUCH_TOPIC.format(roles=", ".join(named))


async def move_button(ctx: AppContext, item: Item, topic: str) -> InlineKeyboardButton:
    """«➡️ в itmo» under a receipt whose news matched an item of another topic: pressed, it moves it (no «Нет»)."""
    action_id = await ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, ?)",
                                     ("move", f"{topic} 0 {NO_DAY} {item.id}", ctx.clock.now().isoformat()))
    title = clip(item.title, 24, squash=True)
    return InlineKeyboardButton(text=f"➡️ «{title}» в {topic}", callback_data=f"ia:{action_id}:y")


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    from planner.services.chat_actions.drop import removes

    topic, undated, _, words = _move_arg(p.arg)
    if undated and topic is None and removes(question):  # «убери клк» is no «без даты»: drop's
        return Prepared(proposed=Proposed("drop", words))
    asked, proposed = await move_question(ctx, p, question)
    return Prepared(asked) if proposed is None else Prepared(proposed=proposed, closing=asked)


async def apply(ctx: AppContext, p: Proposed) -> str:
    topic, undated, word, item_id = _move_arg(p.arg)
    day = date.fromisoformat(word) if word != NO_DAY else None
    item = await ctx.items.get(int(item_id))
    if item is None or item.status != ItemStatus.ACTIVE:
        return "<i>уже закрыто</i>"
    if not moves(item, topic, undated, day, _local_day(ctx, item)):  # «Да» twice, or it moved meanwhile
        return f"<i>и так {escape(where(topic, undated, day))}: ничего не менял</i>"
    await move(ctx, int(item_id), topic, undated, day)
    return f"✅ <i>перенёс: {escape(where(topic, undated, day))}</i>"
