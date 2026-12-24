
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from planner.models import Item, ItemStatus
from planner.services.agenda import occurrences
from planner.services.chat_actions.done import _same_word, says_close
from planner.services.chat_actions.drop import REMOVE_RE, _tokens, date_off, removes
from planner.services.chat_actions.move import MOVE_VERB_RE, MOVED_RE, day_spans
from planner.services.rights import SETTINGS_ALLOWED
from planner.text.asked import no_deed
from planner.text.study import when
from planner.topics import NO_LLM_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

NOT_CHANGED = "План этим сообщением не менял."
SETTING_NOT_CHANGED = "…"
_CLAUSE_RE = re.compile(r"…")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n")
_TELLS_RE = re.compile(r"(?<!не )\b(?:перенеси|переставь|поставь|сдвинь|передвинь|подвинь|перекинь|отложи|закрой|удали|"
                       r"…")
_OVER_RE = re.compile(r"…")
_OFF_RE = re.compile(r"…")
_PAST_RE = re.compile(r"…")
_INFINITIVE_RE = re.compile(r"…")
_LIGHT = frozenset({"уже", "…", "все", "давай", "лучше", "надо", "нужно", "…", "можно", "…", "пожалуйста",
                    "вчера", "сегодня", "только", "этой", "эту", "неделе", "неделю", "…", "план", "…",
                    "…", "…", "…", "срок", "…", "дедлайн", "…", "без", "со", "мне"})
_FOR_WORDS_RE = re.compile(r"^\W*(?:(?:а|ну|пожалуйста|бот|слушай|можешь)\W+)*"
                           r"(?:расскажи|напиши|придумай|сочини|составь|переведи|объясни|поясни|посоветуй|подскажи|дай|"
                           r"…")
_DID_RE = re.compile(r"^\W*(?:(?:ок|окей|да|хорошо|ладно|понял|готово)\W+)?"
                     r"…"
                     r"…"
                     r"…")
_ABOUT_PLAN_RE = re.compile(r"…"
                            r"…")
_GONE_RE = re.compile(r"…")
_FILLERS = frozenset({"есть", "…", "…", "…", "меня", "тебя"})
_NO_RE = re.compile(r"\b(?:не|нет|нечего)\b")
_TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
SMALL = 4  # a shorter word names nothing on its own
_CLOSES_RE = re.compile(r"…")
JUST = timedelta(hours=1)


@dataclass(frozen=True)
class Unmet:

    name: str
    line: str


def _low(text: str) -> str:
    return text.lower().replace("ё", "е")


def _has(words: list[str], word: str) -> bool:
    return any(word == w if word.isdigit() else _same_word(word, w) for w in words)


def _names(text: str, item: Item) -> bool:
    """Every word of the title is in the text, in any form."""
    said, title = _tokens(text), _tokens(item.title)
    return any(len(w) >= SMALL for w in title) and all(_has(said, w) for w in title)


async def unmet(ctx: AppContext, question: str, text: str) -> Unmet | None:
    if no_deed(question) or not text or _FOR_WORDS_RE.search(_low(question)):
        return None
    today = ctx.clock.today()
    items = [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE]) if i.topic not in NO_LLM_ROLES]
    clauses = _clauses(question)
    for item in items:
        if _names(question, item) and _misplaces(ctx, question, item, text, today):
            return _of(ctx, item)
    for clause in clauses:
        for item in items:
            if _names(clause, item) and _asks(ctx, clause, item, today):
                if _says_where(ctx, clause, item, text, today):
                    return None
                if _TELLS_RE.search(_low(clause)) or not await _just_changed(ctx, item):
                    return _of(ctx, item)
    told = next((c for c in clauses if _TELLS_RE.search(_low(c))), None)
    if told and any(_DID_RE.search(_low(x)) for x in _SENTENCE_RE.split(text)):
        return Unmet(told.strip(), NOT_CHANGED)
    return await _not_there(ctx, question, text, items, today)


def _of(ctx: AppContext, item: Item) -> Unmet:
    where = "" if item.meta.get("rrule") else f" · {when(ctx.clock, item) or '…'}"
    return Unmet(item.title, f"{NOT_CHANGED}…{item.title}{where}.")


async def _just_changed(ctx: AppContext, item: Item) -> bool:
    since = ctx.clock.now() - JUST
    return item.id is not None and any(
        not e.undone and not e.group_id.startswith("job:") and datetime.fromisoformat(e.ts) >= since
        for e in await ctx.journal.for_item(item.id))


def _clauses(question: str) -> list[str]:
    parts: list[str] = []
    for part in _CLAUSE_RE.split(question):
        low = MOVE_VERB_RE.sub(" ", REMOVE_RE.sub(" ", _low(part)))
        if parts and low != _low(part) and len(re.findall(rf"…{SMALL},}}", low)) <= 1:
            parts[-1] += f", {part}"
        else:
            parts.append(part)
    return parts


def _on(ctx: AppContext, item: Item, day: date) -> bool:
    if item.start_at is None:
        return False
    if item.meta.get("rrule"):
        return day in occurrences(ctx, item, day, day + timedelta(days=1))
    return ctx.clock.local(item.start_at).date() == day


def _takes_off(clause: str, item: Item) -> bool:
    low = _low(clause)
    verbs = [w for w in _tokens(item.title)[:1] if _INFINITIVE_RE.fullmatch(w)]
    return bool(removes(clause) or date_off(clause) or says_close(clause) or _OVER_RE.search(low) or _OFF_RE.search(low)
                or any(_PAST_RE.fullmatch(w) and _same_word(w, v) for w in _tokens(clause) for v in verbs))


def _asks(ctx: AppContext, clause: str, item: Item, today: date) -> bool:
    low, days = _low(clause), {day for day, *_ in day_spans(clause, today)}
    off = _takes_off(clause, item)
    if not off and days and all(_on(ctx, item, day) for day in days):
        return False
    return bool(_TELLS_RE.search(low)) or (bool(off or days or MOVED_RE.search(low) or MOVE_VERB_RE.search(low))
                                           and not _beside(clause, item, today))


def _beside(clause: str, item: Item, today: date) -> list[str]:
    low = _bare(clause, today).replace("…", " ")
    for change in (_OFF_RE, _OVER_RE, MOVED_RE, MOVE_VERB_RE, REMOVE_RE, _CLOSES_RE):
        low = change.sub(" ", low)
    title = _tokens(item.title)
    return [w for w in _tokens(low) if len(w) > 1 and w not in _LIGHT and not _has(title, w)]


def _misplaces(ctx: AppContext, question: str, item: Item, text: str, today: date) -> bool:
    his = {day for day, *_ in day_spans(question, today)}
    for sentence in _SENTENCE_RE.split(text):
        if _names(sentence, item):
            days = {day for day, *_ in day_spans(sentence, today)}
            if _GONE_RE.search(_low(sentence)) or (days & his and not any(_on(ctx, item, day) for day in days)):
                return True
    return False


def _says_where(ctx: AppContext, clause: str, item: Item, text: str, today: date) -> bool:
    his, said = ({day for day, *_ in day_spans(x, today)} for x in (clause, text))
    true = {day for day in said if _on(ctx, item, day)}
    echo = {day for day in said & his if day not in true}
    return bool(true - his) or bool(true and not echo and not _takes_off(clause, item))


async def _not_there(ctx: AppContext, question: str, text: str, items: list[Item],
                     today: date) -> Unmet | None:
    his = [w for w in _tokens(_bare(question, today)) if len(w) >= SMALL]
    for sentence in _SENTENCE_RE.split(text):
        low = _low(sentence)
        if not _ABOUT_PLAN_RE.search(low) or _NO_RE.search(low):
            continue
        words = [w for w in _tokens(_bare(_ABOUT_PLAN_RE.sub(" ", low), today))
                 if len(w) >= SMALL and w not in _FILLERS]
        shared = [w for w in words if _has(his, w)]
        if shared and (len(shared) > 1 or len(shared) == len(words)):
            if not any(all(_has(_tokens(i.title), w) for w in shared) for i in items):
                return Unmet(" ".join(shared), NOT_CHANGED)
        hours = _hours(sentence) & _hours(question)
        if hours and not hours & await _known_hours(ctx, items):
            return Unmet(" ".join(sorted(hours)), SETTING_NOT_CHANGED)
    return None


def _bare(text: str, today: date) -> str:
    low = _low(text)
    for _, start, end in reversed(day_spans(low, today)):
        low = f"{low[:start]} {low[end:]}"
    return _TIME_RE.sub(" ", low)


def _hours(text: str) -> set[str]:
    return {f"{int(h):02d}:{m}" for h, m in _TIME_RE.findall(text)}


async def _known_hours(ctx: AppContext, items: list[Item]) -> set[str]:
    values = [str(await ctx.kv.get(key)) for key in SETTINGS_ALLOWED]
    starts = [f"{ctx.clock.local(i.start_at):%H:%M}" for i in items if i.start_at and not i.all_day]
    return _hours(" ".join(values)) | set(starts)
