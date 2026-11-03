
from __future__ import annotations

import re
from datetime import timedelta
from html import escape
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton

from planner.models import Item, ItemStatus
from planner.services import capture
from planner.services.chat_actions.base import _WORD_RE, Prepared, Proposed
from planner.services.chat_actions.done import items_matched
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


def where(topic: str | None, undated: bool) -> str:
    return ", ".join([*([f"в {topic}"] if topic else []), *(["без даты"] if undated else [])])


def _move_arg(arg: str) -> tuple[str | None, bool, str]:
    topic, undated, rest = arg.split(" ", 2)
    return (None if topic == "-" else topic), undated == "1", rest


def moves(item: Item, topic: str | None, undated: bool) -> bool:
    return bool(topic and topic != item.topic) or (undated and item.start_at is not None)


async def move(ctx: AppContext, item_id: int, topic: str | None, undated: bool) -> Item:
    saved = await ctx.actions.move(item_id, topic=topic, undated=undated)
    if topic:
        await capture.follow_move(ctx, saved)
    return saved


async def move_question(ctx: AppContext, p: Proposed, question: str = "") -> tuple[str, Proposed | None]:
    topic, undated, words = _move_arg(p.arg)
    found = await items_matched(ctx, words)
    if not found and THIS_RE.search(question):
        found = await capture.last_recorded(ctx, since=ctx.clock.now() - THIS_WINDOW)
    if not found:
        return (f"Не нашёл в плане «{escape(words)}». Напиши, как дело названо в плане, или ответь на его "
                "…"), None
    item = found[0]
    title = capture.line(ctx, item, topic=False)
    if not moves(item, topic, undated):
        return f"Уже так: {title} · {escape(item.topic or '')}", None
    question = f"<b>Перенести?</b> {title} · {escape(item.topic or '')} → {escape(where(topic, undated))}"
    return question, Proposed("move", f"{topic or '-'} {int(undated)} {item.id}")


async def move_button(ctx: AppContext, item: Item, topic: str) -> InlineKeyboardButton:
    """«➡️ в itmo» under a receipt whose news matched an item of another topic: pressed, it moves it (no «Нет»)."""
    action_id = await ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, ?)",
                                     ("move", f"{topic} 0 {item.id}", ctx.clock.now().isoformat()))
    title = clip(item.title, 24, squash=True)
    return InlineKeyboardButton(text=f"➡️ «{title}» в {topic}", callback_data=f"ia:{action_id}:y")


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    asked, proposed = await move_question(ctx, p, question)
    return Prepared(asked) if proposed is None else Prepared(proposed=proposed, closing=asked)


async def apply(ctx: AppContext, p: Proposed) -> str:
    topic, undated, item_id = _move_arg(p.arg)
    item = await ctx.items.get(int(item_id))
    if item is None or item.status != ItemStatus.ACTIVE:
        return "<i>уже закрыто</i>"
    await move(ctx, int(item_id), topic, undated)
    return f"✅ <i>перенёс: {escape(where(topic, undated))}</i>"
