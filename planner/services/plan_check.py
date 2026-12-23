
from __future__ import annotations

import re
from datetime import date
from typing import TYPE_CHECKING

from planner.models import Item, ItemStatus
from planner.services.chat_actions.done import _same_word, says_close
from planner.services.chat_actions.drop import REMOVE_RE, _tokens, date_off, removes
from planner.services.chat_actions.move import MOVE_VERB_RE, MOVED_RE, day_spans
from planner.services.rights import SETTINGS_ALLOWED
from planner.text.asked import no_deed
from planner.topics import NO_LLM_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

_CLAUSE_RE = re.compile(r"…")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n")
_OVER_RE = re.compile(r"…")
_PAST_RE = re.compile(r"…")
_INFINITIVE_RE = re.compile(r"…")
_ABOUT_PLAN_RE = re.compile(r"…"
                            r"…")
_FILLERS = frozenset({"есть", "…", "…", "…", "меня", "тебя"})
_NO_RE = re.compile(r"\b(?:не|нет|нечего)\b")
_TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
SMALL = 4  # a shorter word names nothing on its own


def _low(text: str) -> str:
    return text.lower().replace("ё", "е")


def _has(words: list[str], word: str) -> bool:
    return any(word == w if word.isdigit() else _same_word(word, w) for w in words)


def _names(text: str, item: Item) -> bool:
    """Every word of the title is in the text, in any form."""
    said, title = _tokens(text), _tokens(item.title)
    return any(len(w) >= SMALL for w in title) and all(_has(said, w) for w in title)


def _asks_plainly(clause: str, item: Item) -> bool:
    low = _low(clause)
    if (removes(clause) or date_off(clause) or says_close(clause) or MOVED_RE.search(low) or MOVE_VERB_RE.search(low)
            or _OVER_RE.search(low)):
        return True
    verbs = [w for w in _tokens(item.title)[:1] if _INFINITIVE_RE.fullmatch(w)]
    return any(_PAST_RE.fullmatch(w) and _same_word(w, v) for w in _tokens(clause) for v in verbs)


async def unmet(ctx: AppContext, question: str, text: str) -> str:
    if no_deed(question) or not text:
        return ""
    today = ctx.clock.today()
    items = [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE]) if i.topic not in NO_LLM_ROLES]
    for clause in _clauses(question):
        for item in items:
            if _names(clause, item) and _passed_over(ctx, clause, item, text, today):
                return item.title
    return await _not_there(ctx, question, text, items, today)


def _clauses(question: str) -> list[str]:
    parts: list[str] = []
    for part in _CLAUSE_RE.split(question):
        low = MOVE_VERB_RE.sub(" ", REMOVE_RE.sub(" ", _low(part)))
        if parts and low != _low(part) and len(re.findall(rf"…{SMALL},}}", low)) <= 1:
            parts[-1] += f", {part}"
        else:
            parts.append(part)
    return parts


def _passed_over(ctx: AppContext, clause: str, item: Item, text: str, today: date) -> bool:
    own = ctx.clock.local(item.start_at).date() if item.start_at else None
    his, said = ({day for day, *_ in day_spans(x, today)} for x in (clause, text))
    if own in said and own not in his:
        return False
    if _asks_plainly(clause, item):
        return True
    if not his or (his == {own} and not item.meta.get("rrule")):
        return False
    return bool(his & said) or _names(text, item) or _NO_RE.search(_low(text)) is not None


async def _not_there(ctx: AppContext, question: str, text: str, items: list[Item], today: date) -> str:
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
                return " ".join(shared)
        hours = _hours(sentence) & _hours(question)
        if hours and not hours & await _known_hours(ctx, items):
            return " ".join(sorted(hours))
    return ""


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
