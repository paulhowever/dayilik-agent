"""«в пт тренировки не будет», «тренировка в чт вместо пт»: one occurrence of a routine off or to another day."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.models import Item, ItemStatus
from planner.services.chat_actions.base import WEEKDAY_SYNONYMS, Prepared, Proposed
from planner.services.chat_actions.done import DONE_SCORE, _score, _words
from planner.text.dates import fmt_day, parse_date_input
from planner.text.ru import clip
from planner.topics import NO_LLM_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

ARROW_RE = re.compile(r"\s*(?:->|→|=>|—>)\s*")
_PROBE_DAY = date(2026, 1, 5)  # any day: normalize() only checks that the model's day is a day at all


def _day_word(text: str) -> str | None:
    """The model's day as one token parse_date_input reads («пятница» → «пт», «9 нояб» → «9_нояб»), or None."""
    words = [WEEKDAY_SYNONYMS.get(w, w) for w in text.lower().replace("ё", "е").split()]
    said = " ".join(w for w in words if w not in ("в", "во", "на"))
    return said.replace(" ", "_") if said and parse_date_input(said, _PROBE_DAY) is not None else None


def _day_of(word: str, today: date) -> date | None:
    return parse_date_input(word.replace("_", " "), today)


def _on(day: date) -> str:
    """«Во вт, 20 окт», «В пт, 23 окт»."""
    return f"{'Во' if day.weekday() == 1 else 'В'} {fmt_day(day)}"


async def routines_matched(ctx: AppContext, words: str) -> list[Item]:
    """The open routines (meta.rrule) the model's words name, best first."""
    wanted = _words(words)
    if not wanted:
        return []
    scored = []
    for item in await ctx.items.query(statuses=[ItemStatus.ACTIVE]):
        if not item.meta.get("rrule") or item.topic in NO_LLM_ROLES:
            continue
        score = _score(wanted, item.title, said=words)
        if score >= DONE_SCORE:
            scored.append((-score, item.id or 0, item))
    return [item for *_, item in sorted(scored, key=lambda s: s[:2])]


async def skip_question(ctx: AppContext, p: Proposed) -> tuple[str, Proposed | None]:
    """«Отменить? тренировка · пт, 23 окт, 19:00» or «Перенести? … → чт, 22 окт» for the routine the words name on
    that day, or what to say instead (no such routine, no occurrence that day)."""
    from planner.services.agenda import occurrence_starts

    day_word, new_word, words = p.arg.split(" ", 2)
    today = ctx.clock.today()
    day = _day_of(day_word, today)
    new = _day_of(new_word, today) if new_word != "-" else None
    found = await routines_matched(ctx, words)
    if day is None or not found:
        return f"Не нашёл повторяющегося «{escape(words)}» в плане. Напиши, как оно названо в плане.", None
    item = found[0]
    starts = occurrence_starts(ctx, item, day, day + timedelta(days=1))
    if not starts:
        return f"{_on(day)} «{escape(item.title)}» и так нет.", None
    title = f"{escape(clip(item.title, 60, squash=True))} · {fmt_day(day)}"
    if not item.all_day:
        title += f", {starts[0]:%H:%M}"
    if new is None:
        return f"<b>Отменить?</b> {title}", Proposed("skip", f"{item.id} {day.isoformat()} -")
    if new == day:
        return f"Уже так: {title}", None
    if occurrence_starts(ctx, item, new, new + timedelta(days=1)):  # a one-off there would be its twin
        return f"{_on(new)} «{escape(item.title)}» и так есть.", None
    return (f"<b>Перенести?</b> {title} → {fmt_day(new)}",
            Proposed("skip", f"{item.id} {day.isoformat()} {new.isoformat()}"))


async def _skip(ctx: AppContext, arg: str) -> str:
    """«Да»: the day leaves the series (meta.skip); a move adds a one-off on the new day at the same time. One
    journal group: /undo takes back both."""
    from planner.services.agenda import occurrence_starts

    item_id, day_iso, new_iso = arg.split(" ")
    item = await ctx.items.get(int(item_id))
    if item is None or item.status != ItemStatus.ACTIVE or not item.meta.get("rrule"):
        return "<i>уже закрыто</i>"
    day = date.fromisoformat(day_iso)
    starts = occurrence_starts(ctx, item, day, day + timedelta(days=1))
    if day_iso in (item.meta.get("skip") or []) or not starts:  # a second «Да» for that day
        return "<i>уже снято</i>"
    async with ctx.actions.group("skip", actor="user") as g:
        meta = {**item.meta, "skip": sorted({*(item.meta.get("skip") or []), day_iso})}
        await g.save(item, item.copy(meta=meta), "edit")
        if new_iso != "-":
            start = datetime.combine(date.fromisoformat(new_iso), starts[0].timetz())
            length = (item.end_at - item.start_at) if item.end_at and item.start_at else None
            await g.save(None, Item(
                type=item.type, title=item.title, topic=item.topic, status=ItemStatus.ACTIVE, subject=item.subject,
                start_at=start, end_at=start + length if length else None, all_day=item.all_day,
                meta={"moved_from": day_iso, "series": item.id}), "create")
    if new_iso == "-":
        return f"✅ <i>отменил: {fmt_day(day)}</i>"
    return f"✅ <i>перенёс: {fmt_day(day)} → {fmt_day(date.fromisoformat(new_iso))}</i>"


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    asked, proposed = await skip_question(ctx, p)
    return Prepared(asked) if proposed is None else Prepared(proposed=proposed, closing=asked)


async def apply(ctx: AppContext, p: Proposed) -> str:
    return await _skip(ctx, p.arg)
