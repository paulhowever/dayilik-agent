"""«сдал лабу по стате»: the open plan item the model's words name, «Закрыть?» and «Да»."""

from __future__ import annotations

import os
import re
from uuid import uuid4
from html import escape
from typing import TYPE_CHECKING

from planner.models import STAGE_LABELS, Item, ItemStatus, ItemType, Stage
from planner.services import capture
from planner.services.actions import NEXT_STAGE
from planner.services.chat_actions.base import _WORD_RE, WORD_SYNONYMS, Prepared, Proposed
from planner.text.deadlines import _FILLER, deadline_kind, task_title
from planner.topics import NO_LLM_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

DONE_SCORE = 0.5
CLOSE_RE = re.compile(r"(?<![\wё])(?:закр\w*|сдал\w*|залил\w*|полностью)", re.IGNORECASE)
CLOSE_MARK = ":close"


def _words(text: str) -> list[str]:
    words = (w.replace("ё", "е") for w in _WORD_RE.findall(text.lower()))
    return [WORD_SYNONYMS.get(w) or w for w in words if len(w) >= 2]


def _same_word(a: str, b: str) -> bool:
    """One word in two forms: «лабу» and «лаба», «стате» and «статистика», «вычгему» and «вычгем»."""
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    common = len(os.path.commonprefix([a, b]))
    return common >= max(3, min(len(a), len(b)) - 2)


def _score(words: list[str], title: str) -> float:
    words = [w for w in words if w not in _FILLER and not w.startswith("лаб")]
    have = _words(title)
    hits = [w for w in words if any(_same_word(w, t) for t in have)]
    return len(hits) / len(words) if hits else 0.0


async def items_matched(ctx: AppContext, words: str) -> list[Item]:
    wanted = _words(words)
    if not wanted:
        return []
    now = ctx.clock.now()
    scored = []
    for item in await ctx.items.query(statuses=[ItemStatus.ACTIVE]):
        if item.type == ItemType.NOTE or item.meta.get("rrule") or item.topic in NO_LLM_ROLES:
            continue
        score = _score(wanted, item.title)
        if score >= DONE_SCORE:
            far = abs((item.start_at - now).total_seconds()) if item.start_at else float("inf")
            scored.append((-score, far, item.id or 0, item))
    return [item for *_, item in sorted(scored, key=lambda s: s[:3])]


def done_question(item: Item, line: str, *, close: bool = False) -> str:
    """«Закрыть? …», or the stage step a study item takes on «Сделано»."""
    if not close and item.stage in NEXT_STAGE and item.status == ItemStatus.ACTIVE:
        step = f"{STAGE_LABELS[Stage(item.stage)]} → {STAGE_LABELS[Stage(NEXT_STAGE[item.stage])]}"
        return f"<b>Отметить стадию?</b> {line} · {step}"
    return f"<b>Закрыть?</b> {line}"


async def twins(ctx: AppContext, item: Item) -> list[Item]:
    task = task_title(item.title).casefold()
    if not task or not deadline_kind(item.title):
        return []
    return [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE])
            if i.id != item.id and i.subject == item.subject and i.topic == item.topic
            and deadline_kind(i.title)
            and task_title(i.title).casefold() == task]


async def _close(ctx: AppContext, item_id: int, *, close: bool = False, group_id: str | None = None) -> str:
    from planner.services.bus import LinesClosed

    item = await ctx.items.get(item_id)
    if item is None or item.status != ItemStatus.ACTIVE:
        return "<i>уже закрыто</i>"
    saved = await ctx.actions.done(item_id, expected_stage=item.stage or "", close=close,
                                  group_id=group_id)
    if saved.status == ItemStatus.DONE:
        await ctx.bus.publish(LinesClosed(saved.topic, [(saved, True)]))
        return "✅ <i>закрыл</i>"
    return f"✅ <i>стадия: {STAGE_LABELS[Stage(saved.stage)]}</i>" if saved.stage else "✅"


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    found = await items_matched(ctx, p.arg)
    if not found and not ctx.is_main:
        return Prepared(f"Не нашёл в плане «{escape(p.arg)}». Напиши, как дело названо в плане.")
    if not found:
        return Prepared(f"Не нашёл в плане «{escape(p.arg)}». Напиши, как дело названо в плане, или "
                        "закрой его вечером кнопкой «Сделано».")
    close = bool(CLOSE_RE.search(question))
    item = found[0]
    closing = done_question(item, capture.line(ctx, item, topic=False), close=close)
    pair = [] if closing.startswith("<b>Отметить") else await twins(ctx, item)
    ids = ",".join(str(i.id) for i in [item, *pair])
    lines = "".join("\n" + capture.line(ctx, i, topic=False) for i in pair)
    return Prepared(proposed=Proposed("done", f"{ids}{CLOSE_MARK if close else ''}"), closing=closing + lines)


async def apply(ctx: AppContext, p: Proposed) -> str:
    ids, mark, _ = p.arg.partition(CLOSE_MARK)
    first, *rest = (int(i) for i in ids.split(","))
    group_id = uuid4().hex
    result = await _close(ctx, first, close=bool(mark), group_id=group_id)
    for item_id in rest:
        await _close(ctx, item_id, close=True, group_id=group_id)
    return result
