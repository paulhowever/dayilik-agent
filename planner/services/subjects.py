
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from planner.llm.base import LLMError
from planner.models import ItemStatus
from planner.services.parse import SUBJECTS_STATE
from planner.text.study import is_myitmo
from planner.text.subjects import clean, named_in

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

STATE = SUBJECTS_STATE
STUDY_ROLE = "itmo"  # an item of one of his subjects is study
TASK = "subject_words"
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"subjects": {"type": "array", "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "words": {"type": "array", "items": {"type": "string"}}},
        "required": ["name", "words"]}}},
    "required": ["subjects"],
}
SYSTEM = """…
…
…
…"""


def name_of(title: str) -> str:
    """«Общее языкознание (лекция)» → «Общее языкознание»; «Матан (углубл.) (лекция)» keeps «(углубл.)»."""
    head, sep, tail = title.rpartition(" (")
    return " ".join((head if sep and tail.endswith(")") else title).split())


async def semester(ctx: AppContext) -> list[str]:
    """The names of the subjects of his my.itmo classes still ahead, each once, sorted."""
    items = await ctx.items.query(statuses=[ItemStatus.ACTIVE], start_from=ctx.clock.now())
    return sorted({name_of(i.title) for i in items if is_myitmo(i)}, key=str.lower)


async def words(ctx: AppContext) -> dict[str, list[str]]:
    got = await ctx.kv.get(STATE)
    return {str(k): [str(w) for w in v] for k, v in got.items()} if isinstance(got, dict) else {}


async def refresh(ctx: AppContext) -> None:
    names = await semester(ctx)
    if not names:
        return  # no classes ahead (a break, a failed sync): the list stays as it was
    known = await words(ctx)
    fresh = {n: known.get(n, []) for n in names}
    new = [n for n in names if n not in known]
    if new:
        try:
            data = await ctx.llm.complete(TASK, SCHEMA, "text", system=SYSTEM,
                                          content="Предметы:\n" + "\n".join(f"- {n}" for n in new))
            for row in data.get("subjects") or []:
                if isinstance(row, dict) and str(row.get("name") or "").strip() in new:
                    fresh[str(row["name"]).strip()] = clean(row.get("words") or [])
        except LLMError as exc:  # BudgetExceeded and PoolExhausted too
            log.warning("subject words for %d subjects failed: %s", len(new), type(exc).__name__)
    if fresh != known:
        await ctx.kv.set(STATE, fresh)


async def named(ctx: AppContext, text: str) -> str | None:
    """The one subject of his the text names, or None."""
    return named_in(text, await semester(ctx), await ctx.glossary.all(), await words(ctx))
