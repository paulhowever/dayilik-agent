
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from aiogram.types import InlineKeyboardMarkup

from planner.services.access import kb
from planner.services.notify import in_quiet_hours
from planner.storage import log_tag

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.access import Access

log = logging.getLogger("planner.services.access")

WIZARD = "state:wizard"
ASKED = "state:wizard_asked"
DONE = "done"
SKIP = "skip"
SKIPPED = "…"


class Reply(NamedTuple):
    text: str
    markup: InlineKeyboardMarkup | None = None
    after: Callable[[AppContext], Awaitable[object]] | None = None


@dataclass(frozen=True)
class Question:
    key: str  # «wiz:<key>:<choice>»
    order: int  # its place among the questions
    text: str  # {owner}: the owner's name
    options: tuple[tuple[str, str], ...]  # (button, choice)
    answer: Callable[[AppContext, str], Awaitable[Reply]]

    def markup(self) -> InlineKeyboardMarkup:
        return kb(*([(label, f"wiz:{self.key}:{choice}")] for label, choice in (*self.options, ("Пропустить", SKIP))))


async def questions(ctx: AppContext) -> list[Question]:
    """The features' questions in order; a failing step is a log line, the rest are still asked."""
    found = []
    for step in ctx.onboarding:
        try:
            question = await step(ctx)
        except Exception:
            log.exception("an onboarding step failed for %s", log_tag(ctx.owner.id))
            continue
        if isinstance(question, Question):
            found.append(question)
    return sorted(found, key=lambda q: q.order)


async def start(ctx: AppContext) -> None:
    steps = await questions(ctx)
    await ctx.kv.set(WIZARD, steps[0].key if steps else DONE)


def lock(ctx: AppContext) -> asyncio.Lock:
    return ctx.extras.setdefault("wizard:lock", asyncio.Lock())


async def answer(ctx: AppContext, key: str, choice: str) -> Reply | None:
    async with lock(ctx):
        if await ctx.kv.get(WIZARD) != key:
            return None
        steps = await questions(ctx)
        n = next((i for i, q in enumerate(steps) if q.key == key), None)
        if n is None or choice not in {SKIP, *(c for _, c in steps[n].options)}:
            return None
        reply = Reply("") if choice == SKIP else await steps[n].answer(ctx, choice)
        await ctx.kv.set(WIZARD, steps[n + 1].key if n + 1 < len(steps) else DONE)
        return reply


async def ask(acc: Access, ctx: AppContext, step: str, *, resumed: bool) -> bool:
    question = next((q for q in await questions(ctx) if q.key == step), None)
    return question is not None and await tell(acc, ctx, question.text, question.markup(), resumed=resumed)


async def tell(acc: Access, ctx: AppContext, text: str, markup: InlineKeyboardMarkup | None = None, *,
               resumed: bool) -> bool:
    uid = ctx.owner.id
    if uid is None:
        return False
    if resumed and in_quiet_hours(ctx.clock.now(), await ctx.kv.get("quiet_hours")):
        _, why = await ctx.notifier.send_why("wizard", await acc.named_text(text), topic="bot", kb=markup)
        return why == "quiet_hours"
    return await acc._tell(uid, text, markup=markup) is not None
