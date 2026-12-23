"""Another person's /dd: his own open deadlines, his deeds without a date and his latest notes, drawn by code as
services/days draws his /day and /week (which list dated items only). The group's study work follows it in
features/study once he joined the group's layer.

/dd is his own command: nothing here is sent unasked, so the rule «a deed without a date is never listed by itself»
(the morning, the evening, the deadlines job) holds.
"""

from __future__ import annotations

from datetime import timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.features.study.lines import open_items
from planner.features.study.pairs import current, week_blocks
from planner.models import ItemStatus, ItemType
from planner.services.agenda import hhmm, local_day, occurrences
from planner.services.dedupe import unique
from planner.text import importance
from planner.topics import IGNORED_ROLES, NON_PLAN_TOPICS

if TYPE_CHECKING:
    from datetime import date

    from planner.context import AppContext
    from planner.models import Item

EMPTY_DD = "⏳ Дедлайнов и дел без даты нет"
EMPTY_IMPORTANT = "Важных дел нет. Пометить: «важно» в начале строки или ответом на квитанцию"
IMPORTANT = frozenset({"важное", "важно", "важные", "!"})  # «/dd важное»: his high deeds only
NOTES = 5  # his latest notes only, of the last FRESH days: the list is for deeds
NOTE_CHARS = 100
ARTICLE_CHARS = 140  # an article's title and gist
FRESH = timedelta(days=14)  # older notes stay in /q and the model's prompt, not here
ARTICLE = "article"  # meta["kind"] of an AI-radar article (the markets feature writes it)
SERIES_DAYS = 366  # a recurring deadline shows its next day within a year
LIMIT = 3900  # one Telegram message is 4096 characters; a long list is cut at whole lines below that
MORE = "…и ещё — не влезло в одно сообщение"
_SKIP = NON_PLAN_TOPICS | IGNORED_ROLES  # not his plan (sport, reminders): never in his lists


def _name(item: Item, chars: int | None = None) -> str:
    text = " ".join(item.title.split())
    if chars is not None and len(text) > chars:
        text = text[:chars].rsplit(" ", 1)[0] + "…"
    return escape(text)


def _article(item: Item) -> str:
    link = item.meta.get("link")
    name = _name(item, ARTICLE_CHARS)
    if isinstance(link, str) and link.startswith(("https://", "http://")):
        return f'<a href="{escape(link)}">{name}</a>'
    return name


async def _deadlines(ctx: AppContext) -> list[tuple[date, Item]]:
    """His open deadlines with a date, by day (the next one of a series), overdue ones first."""
    today = ctx.clock.today()
    found: list[tuple[date, Item]] = []
    for item in await ctx.items.query(statuses=[ItemStatus.ACTIVE], types=[ItemType.DEADLINE], undated=False):
        if item.topic in _SKIP or item.start_at is None:
            continue
        if item.meta.get("rrule"):
            days = occurrences(ctx, item, today, today + timedelta(days=SERIES_DAYS))
            if days:
                found.append((days[0], item))
        else:
            found.append((local_day(ctx, item.start_at), item))
    kept = {id(i) for i in unique(ctx, [i for _, i in found])}
    return sorted([(d, i) for d, i in found if id(i) in kept], key=lambda r: (r[0], hhmm(ctx, r[1]) or ""))


def asks_important(asked: str) -> bool:
    return " ".join(asked.lower().split()) in IMPORTANT


async def deeds_text(ctx: AppContext, *, important: bool = False) -> str:
    """His deadlines, then his deeds without a date (high first, low last), then his latest notes; EMPTY_DD when he
    has none of them. «!» marks a high deed. The owner's «me» is wishes, not deeds: it never shows here (a guest's
    «me» is his own and stays). important: his high deeds only, no notes (EMPTY_IMPORTANT when none)."""
    def kept(item: Item) -> bool:
        return not important or importance.rank(item.meta) == 0

    skip = _SKIP | {"me"} if ctx.forum else _SKIP  # the forum's «me» topic
    blocks = []
    dated = await _deadlines(ctx)
    events = [(local_day(ctx, i.start_at), i) for i in await open_items(ctx)
              if i.type == ItemType.EVENT and i.start_at is not None]  # his study events (not my.itmo's classes)
    dated = current(ctx.clock, sorted([r for r in [*dated, *events] if kept(r[1])],
                                      key=lambda r: (r[0], hhmm(ctx, r[1]) or "", importance.rank(r[1].meta))))
    if dated:
        blocks.append("\n\n".join([f"📚 <b>Твоё по неделям</b> · {len(dated)}",
                                    *week_blocks(ctx.clock, dated, marked=True)]))
    undated = [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE], undated=True)
               if i.type != ItemType.NOTE and i.topic not in skip and kept(i)]
    if undated:
        undated = sorted(unique(ctx, undated), key=lambda i: importance.rank(i.meta))
        blocks.append("📝 <b>Без даты</b>\n" + "\n".join(f"• {importance.mark(i.meta)}{_name(i)}" for i in undated))
    if important:
        return "\n\n".join(blocks) or EMPTY_IMPORTANT
    now = ctx.clock.now()
    since = now - FRESH
    notes = sorted([i for i in await ctx.items.query(statuses=[ItemStatus.PROPOSED, ItemStatus.ACTIVE],
                                                     types=[ItemType.NOTE])
                    if i.topic not in skip and (i.created_at is None or i.created_at >= since)],
                   key=lambda i: (i.created_at or now, i.id or 0), reverse=True)
    articles = [i for i in notes if i.meta.get("kind") == ARTICLE][:NOTES]
    if articles:
        blocks.append("📰 <b>Почитать</b>\n" + "\n".join(f"• {_article(i)}" for i in articles))
    latest = [i for i in notes if i.meta.get("kind") != ARTICLE][:NOTES]
    if latest:
        blocks.append("💡 <b>Заметки</b>\n" + "\n".join(f"• {_name(i, NOTE_CHARS)}" for i in latest))
    return "\n\n".join(blocks) or EMPTY_DD


def fit(text: str) -> str:
    """The text while it fits one message, cut at a whole line, then MORE."""
    if len(text) <= LIMIT:
        return text
    kept, size = [], len(MORE) + 1
    for line in text.split("\n"):
        if size + len(line) + 1 > LIMIT:
            break
        kept.append(line)
        size += len(line) + 1
    return "\n".join([*kept, MORE])
