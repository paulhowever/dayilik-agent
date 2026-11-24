
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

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

type Reply = tuple[str, InlineKeyboardMarkup | None]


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


async def answer(ctx: AppContext, key: str, choice: str) -> Reply | None:
    async with ctx.extras.setdefault("wizard:lock", asyncio.Lock()):
        if await ctx.kv.get(WIZARD) != key:
            return None
        steps = await questions(ctx)
        n = next((i for i, q in enumerate(steps) if q.key == key), None)
        if n is None or choice not in {SKIP, *(c for _, c in steps[n].options)}:
            return None
        reply: Reply = ("", None) if choice == SKIP else await steps[n].answer(ctx, choice)
        await ctx.kv.set(WIZARD, steps[n + 1].key if n + 1 < len(steps) else DONE)
        return reply


async def ask(acc: Access, ctx: AppContext) -> bool:
    step, uid = await ctx.kv.get(WIZARD), ctx.owner.id
    question = next((q for q in await questions(ctx) if q.key == step), None)
    if question is None or uid is None:
        return False
    if await acc._tell(uid, question.text, markup=question.markup()) is not None:
        await ctx.kv.set(ASKED, step)
    return True


async def resume(acc: Access, ctx: AppContext) -> None:
    step = await ctx.kv.get(WIZARD)
    if step in (None, DONE) or await ctx.kv.get(ASKED) == step:
        return
    if not in_quiet_hours(ctx.clock.now(), await ctx.kv.get("quiet_hours")):
        await ask(acc, ctx)
        return
    question = next((q for q in await questions(ctx) if q.key == step), None)
    if question is not None:
        await ctx.notifier.send("wizard", await acc.named_text(question.text), topic="bot", kb=question.markup())
        await ctx.kv.set(ASKED, step)
