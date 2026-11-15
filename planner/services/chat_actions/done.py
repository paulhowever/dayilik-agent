"""«сдал лабу по стате»: the open plan item the model's words name, «Закрыть?» and «Да»."""

from __future__ import annotations

import os
import re
from html import escape
from typing import TYPE_CHECKING
from uuid import uuid4

from planner.models import STAGE_LABELS, Item, ItemStatus, ItemType, Stage
from planner.services import capture
from planner.services.actions import NEXT_STAGE
from planner.services.chat_actions.base import _WORD_RE, WORD_SYNONYMS, Prepared, Proposed
from planner.text.deadlines import _FILLER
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
    have = _words(title)
    found = [(w, any(_same_word(w, t) for t in have)) for w in words]
    real = [hit for w, hit in found if w not in _FILLER and not w.startswith("лаб")]
    if not any(real):
        return 0.0
    return sum(real) / len(real) + 0.01 * sum(hit for _, hit in found) / len(found)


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


async def _close(ctx: AppContext, item_id: int, *, close: bool = False,
                 group_id: str | None = None) -> tuple[str, Item | None]:
    """«Да» on «Закрыть?»: the evening «Сделано» — a study item takes its next stage, the rest is done (and is
    praised as a struck-out line by apply, not as the evening's «Сделано»: that one brings the evening clip).
    The item as saved, None when it was closed already."""
    item = await ctx.items.get(item_id)
    if item is None or item.status != ItemStatus.ACTIVE:
        return "<i>уже закрыто</i>", None
    saved = await ctx.actions.done(item_id, expected_stage=item.stage or "", close=close, group_id=group_id)
    if saved.status == ItemStatus.DONE:
        return "✅ <i>закрыл</i>", saved
    return (f"✅ <i>стадия: {STAGE_LABELS[Stage(saved.stage)]}</i>" if saved.stage else "✅"), saved


QUOTED_RE = re.compile(r"^\s*•\s*(?P<title>.+?)\s+·\s")


def pasted_close(question: str) -> bool:
    """He pasted a plan line («• title · day») and said «закрой»: closing by code needs no word from the model."""
    return bool(CLOSE_RE.search(question)) and any(QUOTED_RE.match(line) for line in question.splitlines())


async def quoted_items(ctx: AppContext, text: str) -> list[Item]:
    from planner.services.chat_actions.drop import _tokens, covers

    found: list[Item] = []
    for line in text.splitlines():
        if (m := QUOTED_RE.match(line)) is None:
            continue
        named = [i for i in await items_matched(ctx, m["title"]) if covers(i.title, m["title"])]
        if named:
            found.append(max(named, key=lambda i: len(_tokens(i.title))))
    return found


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    """The items the words name («;» between deeds) and the plan lines he pasted, and «Закрыть? …» for them all, or
    what to say instead (no such item)."""
    found: dict[int, Item] = {}
    for words in p.arg.split(";"):
        if hit := (await items_matched(ctx, words))[:1]:
            found.setdefault(hit[0].id or 0, hit[0])
    for item in await quoted_items(ctx, question):
        found.setdefault(item.id or 0, item)
    # packs.guest_jobs: another person gets no evening message to press «Сделано» in
    if not found and not ctx.runs_instance:
        return Prepared(f"Не нашёл в плане «{escape(p.arg)}». Напиши, как дело названо в плане.")
    if not found:
        return Prepared(f"Не нашёл в плане «{escape(p.arg)}». Напиши, как дело названо в плане, или "
                        "закрой его вечером кнопкой «Сделано».")
    close = bool(CLOSE_RE.search(question))
    items = list(found.values())
    mark = CLOSE_MARK if close else ""
    proposed = Proposed("done", ",".join(str(i.id) for i in items) + mark)
    if len(items) == 1:
        item = items[0]
        closing = done_question(item, capture.line(ctx, item, topic=False), close=close)
        pair = [] if closing.startswith("<b>Отметить") else await ctx.actions.twins(item)
        return Prepared(proposed=proposed, closing=closing + "".join(
            "\n" + capture.line(ctx, i, topic=False) for i in pair))
    lines = []
    for item in items:  # each as alone: «Закрыть?» or its stage step, the other half of a soft/hard pair under it
        asked = done_question(item, capture.line(ctx, item, topic=False), close=close)
        lines.append(asked.partition("</b> ")[2])
        if not asked.startswith("<b>Отметить"):
            lines += [capture.line(ctx, i, topic=False) for i in await ctx.actions.twins(item) if i.id not in found]
    staged = any(not close and i.stage in NEXT_STAGE for i in items)
    head = "<b>Отметить?</b>" if staged else "<b>Закрыть?</b>"
    return Prepared(proposed=proposed, closing=head + "".join("\n" + line for line in lines))


async def apply(ctx: AppContext, p: Proposed) -> str:
    """«12» or «12,14,15», «:close» after them: each closed or stepped in one journal group (one /undo), the closed
    ones praised as one edit."""
    from planner.services.bus import LinesClosed

    marked, mark, _ = p.arg.partition(CLOSE_MARK)
    ids = [int(x) for x in marked.split(",")]
    open_ids = [i for i in ids if (item := await ctx.items.get(i)) is not None and item.status == ItemStatus.ACTIVE]
    said, stepped, group_id = [], 0, uuid4().hex
    for item_id in ids:
        text, saved = await _close(ctx, item_id, close=bool(mark), group_id=group_id)
        said.append(text)
        stepped += saved is not None and saved.status != ItemStatus.DONE
    # closed by this «Да»: by its own step or as the twin of another line of it (soft and hard both pasted)
    closed = [i for i in [await ctx.items.get(x) for x in open_ids] if i is not None and i.status == ItemStatus.DONE]
    for topic in dict.fromkeys(i.topic for i in closed):
        await ctx.bus.publish(LinesClosed(topic, [(i, True) for i in closed if i.topic == topic]))
    if len(ids) == 1:
        return said[0]
    if len(closed) == len(ids):
        return "✅ <i>закрыл все</i>"
    if not closed and not stepped:
        return "<i>уже закрыто</i>"
    parts = [f"закрыл {len(closed)}"] if closed else []
    parts += [f"стадия сдвинута: {stepped}"] if stepped else []
    if missed := len(ids) - len(closed) - stepped:
        parts.append(f"уже закрыты: {missed}")
    return f"✅ <i>{', '.join(parts)}</i>"
