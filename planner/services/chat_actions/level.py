
from __future__ import annotations

import re
from datetime import timedelta
from html import escape
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.models import ItemStatus, ItemType
from planner.services import capture
from planner.services.agenda import hhmm, local_day
from planner.services.chat_actions.base import Proposed
from planner.services.chat_actions.done import items_matched
from planner.services.chat_actions.drop import covers
from planner.text import importance
from planner.text.ru import clip
from planner.topics import IGNORED_ROLES, NON_PLAN_TOPICS

if TYPE_CHECKING:
    from planner.context import AppContext

KIND = "importance"
CHOICES = 3  # «Какой пометить?»: at most this many buttons
WEEK = 7
_LOW = r"не\s+горит|не\s*важн\w*|не\s+срочн\w*|не\s+горящ\w*"
_LEVEL = rf"(?P<lvl>{_LOW}|важн\w*|срочн\w*|горит|обычн\w*)"
# «отчёт теперь важный», «лаба уже не горит», «отчёт — теперь обычное»: the deed, then «теперь / уже» and the word
_NOW_RE = re.compile(rf"^(?P<words>.+?)[\s,—–:-]+(?:теперь|уже|стал[оа]?)\s+(?:это\s+)?{_LEVEL}[\s.!]*$")
# «сделай отчёт важным», «пометь отчёт неважным»
_MAKE_RE = re.compile(rf"^(?:сделай|пометь|отметь|поставь)\s+(?P<words>.+?)\s+(?:как\s+)?{_LEVEL}[\s.!]*$")
_ASK_RE = re.compile(r"^(?:а\s+)?что\s+(?:у\s+меня\s+)?(?:сейчас\s+)?(?:важного|важное|горит|срочного)"
                     r"(?:\s+(?P<when>(?:на\s+)?(?:этой\s+)?неделе|за\s+неделю|(?:на\s+)?сегодня|(?:на\s+)?завтра))?"
                     r"[\s?!.]*$")
_QUESTION_RE = re.compile(r"^(?:почему|зачем|когда|как|что|ли)\b")
_NO_DEED = frozenset({"это", "все", "всё", "оно", "ничего", "мне", "это все", "это всё"})  # «ну это уже не важно»: talk
SAID = {importance.HIGH: "важным", importance.LOW: "«не горит»", "": "обычным"}
HEADS = {"week": "на неделе", "today": "сегодня", "tomorrow": "завтра"}
EMPTY = "Важного {when} нет. Пометить: «важно» в начале строки, ответом на квитанцию или «&lt;дело&gt; теперь важное»."


def _said(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def asked(text: str) -> tuple[str, str] | None:
    """(the words of the deed, the level: high, low or "" — ordinary) or None: no change of a level asked."""
    said = " ".join(text.lower().split())
    m = _NOW_RE.match(said) or _MAKE_RE.match(said)
    if m is None or _QUESTION_RE.match(said):
        return None
    word = m["lvl"]
    lvl = importance.LOW if word.startswith("не") else "" if word.startswith("обычн") else importance.HIGH
    words = re.sub(r"^(?:ну|а|да)\s+", "", m["words"].strip(" ,—–:-"))
    return (words, lvl) if words and words not in _NO_DEED else None


async def card(ctx: AppContext, words: str, lvl: str) -> tuple[str, InlineKeyboardMarkup | None]:
    from planner.services.chat_actions import propose  # the package imports this module

    found = await items_matched(ctx, words)
    found = [i for i in found if covers(words, i.title)] or found[:1]
    if not found:
        return f"Не нашёл в плане «{escape(words)}». Напиши, как дело названо в плане.", None
    if len(found) == 1:
        kb = await propose(ctx, Proposed(KIND, f"{lvl or '-'} {found[0].id}"))
        return f"<b>Пометить {SAID[lvl]}?</b> {capture.line(ctx, found[0], topic=False)}", kb
    rows = []
    for item in found[:CHOICES]:
        action_id = await ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, ?)",
                                         (KIND, f"{lvl or '-'} {item.id}", ctx.clock.now().isoformat()))
        day = local_day(ctx, item.start_at) if item.start_at else None
        label = clip(item.title, 28, squash=True) + (f" · {day:%d.%m}" if day else "")
        rows.append([InlineKeyboardButton(text=label, callback_data=f"ia:{action_id}:y")])
    lines = "\n".join(f"• {capture.line(ctx, i, topic=False)}" for i in found[:CHOICES])
    return f"<b>Какой пометить {SAID[lvl]}?</b>\n{lines}", InlineKeyboardMarkup(inline_keyboard=rows)


async def apply(ctx: AppContext, p: Proposed) -> str:
    from planner.services.capture_edits import LEVEL_SAID, set_level  # it imports the package

    lvl, item_id = p.arg.split(" ", 1)
    item = await ctx.items.get(int(item_id))
    if item is None or item.status != ItemStatus.ACTIVE:
        return "<i>уже закрыто</i>"
    lvl = "" if lvl == "-" else lvl
    if str(item.meta.get(importance.KEY) or "") == lvl:
        return f"<i>и так: {LEVEL_SAID[lvl].removeprefix('Отметил: ').rstrip('.')}</i>"
    await set_level(ctx, item, lvl)
    return f"✅ <i>{LEVEL_SAID[lvl]}</i>"


def asks_important(text: str) -> str | None:
    """«что важного на неделе?», «что горит сегодня»: week, today or tomorrow; None — another question."""
    m = _ASK_RE.match(_said(text))
    if m is None:
        return None
    when = m["when"] or ""
    return "today" if "сегодня" in when else "tomorrow" if "завтра" in when else "week"


async def important_text(ctx: AppContext, when: str) -> str:
    today = ctx.clock.today()
    first = today + timedelta(days=1) if when == "tomorrow" else today
    last = today + timedelta(days=WEEK - 1) if when == "week" else first
    skip = NON_PLAN_TOPICS | IGNORED_ROLES
    high = [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE])
            if importance.rank(i.meta) == 0 and i.type != ItemType.NOTE and i.topic not in skip
            and not i.meta.get("rrule")]
    dated = sorted([(local_day(ctx, i.start_at), i) for i in high if i.start_at is not None],
                   key=lambda r: (r[0], hhmm(ctx, r[1]) or ""))
    dated = [(d, i) for d, i in dated if first <= d <= last]
    blocks = []
    if dated:
        blocks.append(f"<b>Важное {HEADS[when]}</b>\n"
                      + "\n".join(f"• ! {capture.line(ctx, i, topic=False)}" for _, i in dated))
    undated = [i for i in high if i.start_at is None] if when == "week" else []
    if undated:
        blocks.append("📝 <b>Без даты</b>\n" + "\n".join(f"• ! {escape(' '.join(i.title.split()))}" for i in undated))
    return "\n\n".join(blocks) or EMPTY.format(when=HEADS[when])
