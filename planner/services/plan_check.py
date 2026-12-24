"""A reply that comes with no button and nothing recorded while a change was asked for, or while the reply itself says
or offers one: the base is as it was, so one line says so under the reply (NOT_CHANGED).

It is a suspicion, never a proof. So the reply stays whole, and the line names no item and no day: it is true whatever
the reply says and cannot contradict a true one. How the plan stands is not checked for him: a reply that only gives a
wrong day, with no change asked for, passes.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import TYPE_CHECKING

from planner.models import Item, ItemStatus
from planner.services.agenda import occurrences
from planner.services.chat_actions.done import _same_word
from planner.services.chat_actions.drop import _tokens
from planner.services.chat_actions.move import day_spans
from planner.text.asked import no_deed
from planner.topics import NO_LLM_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

NOT_CHANGED = "План этим сообщением не менял."
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n")
# told to the bot: these forms ask for a change; «не переноси» is another form
_TELLS_RE = re.compile(r"(?<!не )\b(?:перенеси|переставь|поставь|сдвинь|передвинь|подвинь|перекинь|отложи|закрой|удали|"
                       r"убери|сотри|вычеркни|выкинь|сними|отмени|отметь|поменяй|измени|переименуй)(?:те)?\b")
# words are asked for, not the plan: a joke, a text for somebody, a translation, an explanation; what stands in quotes
# or after a colon is such a text too
_FOR_WORDS_RE = re.compile(r"^\W*(?:(?:а|ну|пожалуйста|бот|слушай|можешь)\W+)*"
                           r"(?:расскажи|напиши|придумай|сочини|составь|переведи|объясни|поясни|посоветуй|подскажи|дай|"
                           r"сократи|перефразируй|исправь|напомни,? что|покажи|опиши|сравни)\b|:\s")
_QUOTED_RE = re.compile(r"«[^»]*»|\"[^\"]*\"")
# the reply says that it made a change; the verbs of the claim table (guards/claims.py) never come here
_CHANGED_RE = re.compile(r"^\W*(?:(?:ок|окей|да|хорошо|ладно|понял|готово)\W+)?"
                         r"(?:отмени|вычеркну|сдвину|подвину|передвину|перекину|отложи|сня|выкину|переимено?ва)ла?\b")
_OFFERS_RE = re.compile(r"\b(?:предлагаю|давай|могу)\s+(?:перенес|передвин|сдвин|постав|закры|отмети|убра|убер|удали|"
                        r"добав|запис|запиш|внес|вычеркн)\w*")
_DOT_RE = re.compile(r"(?<=\d)[.,](?!\d)")  # «уже на 20.10.»: the end of a sentence hides the date from day_spans
SMALL = 4  # a shorter word names nothing on its own


def _low(text: str) -> str:
    return text.lower().replace("ё", "е")


def _has(words: list[str], word: str) -> bool:
    return any(word == w if word.isdigit() else _same_word(word, w) for w in words)


def _names(text: str, item: Item) -> bool:
    """Every word of the title is in the text, in any form."""
    said, title = _tokens(text), _tokens(item.title)
    return any(len(w) >= SMALL for w in title) and all(_has(said, w) for w in title)


async def passed_over(ctx: AppContext, question: str, text: str) -> bool:
    """The reply may leave him sure of a change that was not made. The caller has made sure that the turn changes,
    offers with a button and records nothing."""
    asked = _low(_QUOTED_RE.sub(" ", question))
    if no_deed(question) or not text or _FOR_WORDS_RE.search(asked):
        return False
    today = ctx.clock.today()
    items = [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE]) if i.topic not in NO_LLM_ROLES]
    # two items may have one name, or one name stand inside another: any of them where the reply says is enough
    fit = [i for i in items if _names(question, i) or _names(text, i)]
    said = _DOT_RE.sub(" ", text)
    if any(_on(ctx, i, day) for day, *_ in day_spans(said, today) for i in fit):
        return False
    tells = bool(_TELLS_RE.search(asked))
    return tells and any(_names(asked, i) for i in items) or any(
        _says_change(sentence, asked, today, tells=tells) for sentence in _SENTENCE_RE.split(text))


def _says_change(sentence: str, asked: str, today: date, *, tells: bool) -> bool:
    """«Вычеркнул …», «Предлагаю перенести …» of what he wrote about; after «убери …» a bare «Вычеркнул.» is enough."""
    low = _low(sentence)
    if _CHANGED_RE.search(low) and tells:
        return True
    rest = _OFFERS_RE.sub(" ", _CHANGED_RE.sub(" ", low))
    if rest == low:
        return False
    for _, start, end in reversed(day_spans(rest, today)):
        rest = f"{rest[:start]} {rest[end:]}"
    return any(len(w) >= SMALL and _has(_tokens(asked), w) for w in _tokens(rest))


def _on(ctx: AppContext, item: Item, day: date) -> bool:
    """The item stands on this day: any day of a series is one of its own, and any day of an event of several days."""
    if item.start_at is None:
        return False
    first = ctx.clock.local(item.start_at).date()
    more = max(ctx.clock.local(item.end_at).date() - first, timedelta()) if item.end_at else timedelta()
    if item.meta.get("rrule"):
        return bool(occurrences(ctx, item, day - more, day + timedelta(days=1)))
    return first <= day <= first + more
