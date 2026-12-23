"""The wizard's first two questions: how to call him — his Telegram name
as the button, another one as a reply to the question in the chat — and what he does. The morning's head says the
name. «Учусь» joins no study layer: the owner adds a guest himself, the summary says so."""

from __future__ import annotations

import re
from html import escape
from typing import TYPE_CHECKING

from planner.services.access.wizard import TYPED, Question, Reply
from planner.services.setting_save import save_settings

if TYPE_CHECKING:
    from planner.context import AppContext

NAME = "call_name"  # how the bot calls him; none: no name in his texts
OCCUPATION = "occupation"  # study | work | other
NAME_MAX = 30
TG = "tg"
# typed as a reply to the question: one word of letters («Анна-Мария» too)
TYPED_NAME = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)?")
HINT = "Другое имя — ответь на это сообщение."
APP_HINT = "Другое имя — ответь в чате на вопрос."
OCCUPATIONS = (("Учусь", "study"), ("Работаю", "work"), ("Другое", "other"))
STUDY_NOTE = "Пары своей группы тебе подключает {owner}."


def is_name(text: str) -> bool:
    return len(text.strip()) <= NAME_MAX and TYPED_NAME.fullmatch(text.strip()) is not None


def telegram_name(ctx: AppContext) -> str:
    """His first name as Telegram gave it, without what HTML would read as a tag."""
    user = ctx.access.users.get(ctx.owner.id) if ctx.access is not None and ctx.owner.id is not None else None
    return " ".join(re.sub(r"[<>&]", "", user.name if user is not None else "").split())[:NAME_MAX].strip()


async def name_question(ctx: AppContext) -> Question:
    name = telegram_name(ctx)
    return Question("name", 0, "Как к тебе обращаться?", ((name, TG),) if name else (), name_answer, hint=HINT,
                    app_hint=APP_HINT, free=is_name)


async def name_answer(ctx: AppContext, choice: str) -> Reply:
    name = choice[len(TYPED):].strip() if choice.startswith(TYPED) else telegram_name(ctx)
    if not name:
        return Reply()
    await save_settings(ctx, {NAME: name})
    return Reply(name_line(name), f"имя {escape(name, quote=False)}", key=NAME, value=name)


def name_line(name: str) -> str:
    """His answer above the next question: HTML there, so escaped here — telegram_name's strip is not the only guard."""
    return f"Имя: {escape(name, quote=False)}"


async def occupation_question(_ctx: AppContext) -> Question:
    return Question(OCCUPATION, 1, "Чем занимаешься?", OCCUPATIONS, occupation_answer)


async def occupation_answer(ctx: AppContext, choice: str) -> Reply:
    """Stored only: no layer, no feature turns on by it."""
    word = next(label for label, key in OCCUPATIONS if key == choice).lower()
    await save_settings(ctx, {OCCUPATION: choice})
    studies = choice == "study" and any(f.name == "study" for f in ctx.features)
    return Reply(f"Занятие: {word}", f"занятие — {word}", STUDY_NOTE if studies else "", key=OCCUPATION, value=choice)


async def call_name(ctx: AppContext) -> str:
    return str(await ctx.kv.get(NAME) or "").strip()
