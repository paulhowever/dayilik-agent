"""«удали отчёт», «убери это из плана»: the item off the plan with «Да»; and «🔁 это …» under a receipt whose news is
an item of the plan on another day («коллок через 2 недели» while «клк по матану» is on 20.10)."""

from __future__ import annotations

import re
from datetime import date
from html import escape
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton

from planner.models import Item, ItemStatus, ItemType
from planner.services import capture
from planner.services.chat_actions.base import _WORD_RE, WORD_SYNONYMS, Prepared, Proposed
from planner.services.chat_actions.done import _same_word, items_matched
from planner.services.chat_actions.move import THIS_RE, THIS_WINDOW, _lies, move
from planner.text.dates import fmt_day
from planner.text.ru import clip

if TYPE_CHECKING:
    from planner.context import AppContext

REMOVE_RE = re.compile(r"\b(?:удали|удалить|удалите|убери|уберите|убрать|сотри|вычеркни|выкинь)\b")
# «убери дату у клк», «сними дедлайн», «без срока»: the date off, not the item (a title may hold «дат», «числ»)
DATE_OFF_RE = re.compile(r"\b(?:удали|удалить|убери|уберите|убрать|сними|снять)\s+(?:у\s+\S+\s+)?"
                         r"(?:дат|дедлайн|срок)\w*|\bбез\s+(?:дат|дедлайн|срок)\w*")
STOP_WORDS = {"по", "до", "на", "в", "во", "к", "с", "и", "для", "из", "от", "за"}
SAME_BUTTONS = 2


def date_off(question: str) -> bool:
    return bool(DATE_OFF_RE.search(question.lower().replace("ё", "е")))


def removes(question: str) -> bool:
    """«убери», «удали клк», «просто убери»: the item off the plan, not «убери дату» (that is «без даты»)."""
    return bool(REMOVE_RE.search(question.lower().replace("ё", "е"))) and not date_off(question)


def _tokens(text: str) -> list[str]:
    """The words that tell a deed, numbers too («лаба 2»): no «по», «до»; «клк» is «коллок»."""
    words = (w.replace("ё", "е") for w in _WORD_RE.findall(text.lower()))
    return [WORD_SYNONYMS.get(w) or w for w in words if w not in STOP_WORDS]


def covers(words: str, title: str) -> bool:
    """Every word of `words` is in the title, a number exactly, and the title has no other number: «коллок»
    covers «клк по матану», «лаба 2 по стате» never covers «лаба 1 по стате», «дз по матану» not «лаба по матану».
    """
    want, have = _tokens(words), _tokens(title)
    if not any(len(w) >= 3 for w in want):
        return False
    numbers = {w for w in want if w.isdigit()}
    if numbers != {w for w in have if w.isdigit()}:
        return False
    return all(any(w == t if w.isdigit() else _same_word(w, t) for t in have) for w in want)


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    """«Убрать из плана? …» for the item all the model's words name (on «это» the last receipt's first), or what
    to say instead. «убери дату у …» the model named a drop is the date off (move)."""
    if date_off(question):
        from planner.services.chat_actions.move import move_question

        asked, proposed = await move_question(ctx, Proposed("move", f"- 1 - {p.arg}"), question)
        return Prepared(asked) if proposed is None else Prepared(proposed=proposed, closing=asked)
    found = [i for i in await items_matched(ctx, p.arg) if covers(p.arg, i.title)]
    if THIS_RE.search(question):
        last = await capture.last_recorded(ctx, since=ctx.clock.now() - THIS_WINDOW)
        if last and (not found or last[0].id in {i.id for i in found}):
            found = last
    if not found:
        return Prepared(f"Не нашёл в плане «{escape(p.arg)}». Напиши, как дело названо в плане.")
    item = found[0]
    lies = _lies(ctx, item, await ctx.plan_roles())  # another person's: only among his roles
    return Prepared(proposed=Proposed("drop", str(item.id)),
                    closing=f"<b>Убрать из плана?</b> {capture.line(ctx, item, topic=False)}{lies}")


async def apply(ctx: AppContext, p: Proposed) -> str:
    item = await ctx.items.get(int(p.arg))
    if item is None or item.id is None or item.status != ItemStatus.ACTIVE:
        return "<i>уже закрыто</i>"
    await ctx.actions.drop(item.id)
    return "🗑 <i>убрал из плана</i>"


# --- the same item on another day ------------------------------------------------------------------------------

def _day(ctx: AppContext, item: Item) -> date | None:
    return ctx.clock.local(item.start_at).date() if item.start_at else None


async def same_items(ctx: AppContext, created: list[Item]) -> list[tuple[Item, Item]]:
    """(new, old): a new dated item whose title names an open item of the same topic on another day — the same
    deed, moved (клк is коллок). Classes from my.itmo are never «the same»."""
    pairs: list[tuple[Item, Item]] = []
    new_ids = {i.id for i in created}
    for new in created:
        if new.type == ItemType.NOTE or new.start_at is None or len(pairs) >= SAME_BUTTONS:
            continue
        for old in await items_matched(ctx, new.title, overdue_first=False):  # the nearest: an old one is no move
            if (covers(new.title, old.title) and old.id not in new_ids and old.topic == new.topic
                    and old.start_at is not None and _day(ctx, old) != _day(ctx, new)
                    and not old.meta.get("schedule_key")):
                pairs.append((new, old))
                break
    return pairs


async def same_button(ctx: AppContext, new: Item, old: Item) -> InlineKeyboardButton:
    """«🔁 это «клк по матану» → вт, 27 окт»: pressed, the old item moves to the new day and the new one goes."""
    action_id = await ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, ?)",
                                     ("same", f"{old.id} {new.id}", ctx.clock.now().isoformat()))
    day = _day(ctx, new)
    title = clip(old.title, 24, squash=True)
    return InlineKeyboardButton(text=f"🔁 это «{title}» → {fmt_day(day) if day else ''}",
                                callback_data=f"ia:{action_id}:y")


async def apply_same(ctx: AppContext, p: Proposed) -> str:
    old_id, new_id = (int(x) for x in p.arg.split())
    old, new = await ctx.items.get(old_id), await ctx.items.get(new_id)
    if (old is None or new is None or old.status != ItemStatus.ACTIVE or new.status != ItemStatus.ACTIVE
            or (day := _day(ctx, new)) is None):  # either one closed or gone meanwhile: nothing to merge
        return "<i>уже закрыто</i>"
    title = escape(clip(old.title, 40, squash=True))
    there = _day(ctx, old) == day  # moved meanwhile: only the second one goes
    if not there:
        await move(ctx, old_id, None, False, day)
    await ctx.actions.drop(new_id)
    if there:
        return f"✅ <i>«{title}» и так на {fmt_day(day)}; второй пункт убрал</i>"
    return f"✅ <i>перенёс «{title}» на {fmt_day(day)}, второй пункт убрал</i>"
