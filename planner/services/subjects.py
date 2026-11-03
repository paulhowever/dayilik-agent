
from __future__ import annotations

from typing import TYPE_CHECKING

from planner.models import ItemStatus
from planner.services.chat_actions.done import _same_word, _words
from planner.text.study import is_myitmo

if TYPE_CHECKING:
    from planner.context import AppContext

STUDY_ROLE = "itmo"  # an item of one of his subjects is study


def name_of(title: str) -> str:
    """«Общее языкознание (лекция)» → «Общее языкознание»; «Матан (углубл.) (лекция)» keeps «(углубл.)»."""
    head, sep, tail = title.rpartition(" (")
    return " ".join((head if sep and tail.endswith(")") else title).split())


async def semester(ctx: AppContext) -> list[str]:
    """The names of the subjects of his my.itmo classes still ahead, each once, sorted."""
    items = await ctx.items.query(statuses=[ItemStatus.ACTIVE], start_from=ctx.clock.now())
    return sorted({name_of(i.title) for i in items if is_myitmo(i)}, key=str.lower)


def named_in(text: str, subjects: list[str], glossary: dict[str, str]) -> str | None:
    said = _words(text)
    said += [w for s in said if s in glossary for w in _words(glossary[s])]
    found = [s for s in subjects if (words := _words(s)) and all(any(_same_word(w, x) for x in said) for w in words)]
    return found[0] if len(found) == 1 else None


async def named(ctx: AppContext, text: str) -> str | None:
    return named_in(text, await semester(ctx), await ctx.glossary.all())
