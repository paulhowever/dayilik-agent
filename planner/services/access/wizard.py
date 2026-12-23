"""The questions after «Согласен»: the welcome's «Начать», then one message in his chat that the
answers edit in place — the answers pile up above as lines, one question under them, its buttons and «Пропустить»; the
last edit is the summary (services/access/decisions). A feature's onboarding step (ctx.onboarding) returns a Question
and what its answer does; the core keeps the step in his own base, shows the questions in their order and takes the
buttons (bot/handlers_access, «wiz:»)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple

from aiogram.types import InlineKeyboardMarkup

from planner.services.access import kb
from planner.services.notify import in_quiet_hours
from planner.storage import log_tag
from planner.text.ru import plural

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.access import Access

log = logging.getLogger("planner.services.access")

WIZARD = "state:wizard"  # BEGIN, the step he is on (Question.key), DONE; no row: he agreed before the wizard existed
ASKED = "state:wizard_asked"  # the step that is on his screen (DONE: the summary or the morning): not again
LINES = "state:wizard_lines"  # his answers so far: [line, said, note, key, value, question] each (Reply)
MSG = "state:wizard_msg"  # the id of the one message the questions are in; none: the one he pressed, or a new one
BEGIN = "begin"  # the welcome is out, its «Начать» (wiz:begin:go) not pressed
GO = "go"
DONE = "done"
SKIP = "skip"
TYPED = "="  # a choice he typed in the chat, not a button's: «=<his words>» (Question.free)
INVITE = "Теперь кинь первое дело или фото расписания."
CHANGE_APP = "Поменять — кнопка «daylik» внизу или словами: «утро в 8»."
CHANGE_WORDS = "Поменять — словами: «утро в 8»."
NOTHING = "Оставил всё как было."

type Then = Callable[[AppContext], Awaitable[tuple[str, InlineKeyboardMarkup | None] | None]]


class Reply(NamedTuple):
    line: str = ""  # the row his answer leaves above the next question: «Курсы в утре: да»
    said: str = ""  # its words in the summary «Настроил: …»: «курсы в утре»; blank: not there
    note: str = ""  # a sentence under the summary
    after: Callable[[AppContext], Awaitable[object]] | None = None  # run once the next question is out, no lock held
    key: str = ""  # the setting the answer wrote, and its value: an /undo since takes the line out
    value: object = None


@dataclass(frozen=True)
class Question:
    key: str  # «wiz:<key>:<choice>»
    order: int  # its place among the questions
    text: str  # {owner}: the owner's name
    options: tuple[tuple[str, str], ...]  # (button, choice)
    answer: Callable[[AppContext, str], Awaitable[Reply]]
    then: Then | None = None  # a message of its own after the summary, or None
    hint: str = ""  # a line under the question in the chat: «Другое имя — ответь на это сообщение.»
    app_hint: str = ""  # the same line as the Mini App says it
    free: Callable[[str], bool] | None = None  # his own words in the chat are an answer too, when this says so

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


async def start(ctx: AppContext) -> bool:
    """His step after «Согласен»: the welcome's «Начать» when there are questions (True), else the end."""
    steps = await questions(ctx)
    await ctx.kv.set(LINES, [])
    await ctx.kv.set(WIZARD, BEGIN if steps else DONE)
    return bool(steps)


async def step(ctx: AppContext) -> str | None:
    """The step he is on. One no question has any more (a deploy removed it) moves on to
    the first one left, or to DONE: never stuck on a question that cannot be shown or answered."""
    found = await ctx.kv.get(WIZARD)
    if found in (None, BEGIN, DONE):
        return found
    steps = await questions(ctx)
    if any(q.key == found for q in steps):
        return found
    moved = steps[0].key if steps else DONE
    log.info("wizard step %s of %s is gone, now %s", found, log_tag(ctx.owner.id), moved)
    await ctx.kv.set(WIZARD, moved)
    return moved


def begin_markup(n: int) -> InlineKeyboardMarkup:
    return kb([(f"Начать · {n} {plural(n, 'вопрос', 'вопроса', 'вопросов')}", f"wiz:{BEGIN}:{GO}")])


def lock(ctx: AppContext) -> asyncio.Lock:
    """One thing at a time for him: an answer stored, a question shown (a double tap waits and finds it done)."""
    return ctx.extras.setdefault("wizard:lock", asyncio.Lock())


async def answer(ctx: AppContext, key: str, choice: str) -> Reply | None:
    """His press: the answer stored and the step moved on; None when this step is not the one he is on (a second tap,
    an old button) or has no such choice. SKIP stores nothing and leaves no line."""
    async with lock(ctx):
        if await step(ctx) != key:
            return None
        steps = await questions(ctx)
        if key == BEGIN:
            if choice != GO:
                return None
            await ctx.kv.set(WIZARD, steps[0].key if steps else DONE)
            return Reply()
        n = next((i for i, q in enumerate(steps) if q.key == key), None)
        if n is None:
            return None
        free = steps[n].free
        if choice not in {SKIP, *(c for _, c in steps[n].options)} and not (
                free is not None and choice.startswith(TYPED) and free(choice[1:])):
            return None
        reply = Reply() if choice == SKIP else await steps[n].answer(ctx, choice)
        if reply.line or reply.said or reply.note:
            # asked again after «Назад»: the answer before stays under this one — an /undo of this one brings it back
            # (kept shows whichever the setting still holds); the same answer again, or one that wrote nothing, goes
            row = [reply.line, reply.said, reply.note, reply.key, reply.value, key]
            rows = [r for r in await ctx.kv.get(LINES) or []
                    if r[5:6] != [key] or (r[3] and r[3:5] != row[3:5])]
            await ctx.kv.set(LINES, [*rows, row])
        await ctx.kv.set(WIZARD, steps[n + 1].key if n + 1 < len(steps) else DONE)
        return reply


async def typed(ctx: AppContext, text: str, under: int | None) -> str | None:
    """The question his words in the chat answer: a reply to the wizard's own message (`under`: the message he
    replied to) while a question that takes words is on it, and the words fit. Words that are no reply are his deed."""
    found = await step(ctx)
    if found in (None, BEGIN, DONE) or under is None or await ctx.kv.get(ASKED) != found \
            or await ctx.kv.get(MSG) != under:
        return None
    question = next((q for q in await questions(ctx) if q.key == found), None)
    return found if question is not None and question.free is not None and question.free(text) else None


async def back(ctx: AppContext) -> bool:
    """«Назад» in the Mini App: the question before the one he is on is asked again (its answer holds until he gives
    another). False: he is on the first one, or on none."""
    async with lock(ctx):
        found, steps = await step(ctx), await questions(ctx)
        n = next((i for i, q in enumerate(steps) if q.key == found), 0)
        if not n:
            return False
        await ctx.kv.set(WIZARD, steps[n - 1].key)
        return True


async def view(ctx: AppContext) -> dict[str, Any] | None:
    """The Mini App's screen at his step (GET /api/wizard): the question, its place and its choices; before «Начать»
    the first one (the button is the chat's). None: he has no wizard, or it is over. Reads only."""
    found, steps = await step(ctx), await questions(ctx)
    if found == BEGIN and steps:
        found = steps[0].key
    n = next((i for i, q in enumerate(steps) if q.key == found), None)
    if n is None:
        return None
    shown = {"key": steps[n].key, "n": n + 1, "of": len(steps), "text": steps[n].text,
             "options": [list(option) for option in steps[n].options]}
    return {**shown, "hint": steps[n].app_hint} if steps[n].app_hint else shown


async def page(ctx: AppContext, step: str) -> tuple[str, InlineKeyboardMarkup] | None:
    """The wizard's message at that step: his answers so far, then «2 из 3. <question>»."""
    steps = await questions(ctx)
    n = next((i for i, q in enumerate(steps) if q.key == step), None)
    if n is None:
        return None
    asked_again = {q.key for q in steps[n:]}  # after «Назад»: an answer is not above its own question
    head = "\n".join(line for line, _, _ in await kept(ctx, but=asked_again) if line)
    ask = f"{n + 1} из {len(steps)}. {steps[n].text}" + (f"\n{steps[n].hint}" if steps[n].hint else "")
    return (f"{head}\n\n{ask}" if head else ask), steps[n].markup()


async def kept(ctx: AppContext, *, but: Collection[str] = ()) -> list[tuple[str, str, str]]:
    """His answers that still hold: one whose setting is no longer what it wrote (an /undo since) is gone. `but`:
    without the answers to these questions."""
    found = []
    for line, said, note, *setting in await ctx.kv.get(LINES) or []:
        key, value, asked = (setting + ["", None, ""])[:3]
        if asked not in but and (not key or await ctx.kv.get(key) == value):
            found.append((line, said, note))
    return found


def outcome(lines: list[tuple[str, str, str]]) -> str:
    """What changed, in one line (the summary's first; the Mini App's «Готово»)."""
    said = [s for _, s, _ in lines if s]
    return f"Настроил: {' · '.join(said)}." if said else NOTHING


async def summary(ctx: AppContext, *, app: bool, invite: bool) -> str:
    """The last edit: one line of what changed, the notes, how to change it, the invitation to the first deed."""
    lines = await kept(ctx)
    text = "\n".join([outcome(lines), *(n for _, _, n in lines if n),
                      CHANGE_APP if app else CHANGE_WORDS])
    return f"{text}\n\n{INVITE}" if invite else text


async def show(acc: Access, ctx: AppContext, text: str, markup: InlineKeyboardMarkup | None, *, resumed: bool,
               msg_id: int | None) -> bool:
    """The wizard's one message: edited in place (an edit makes no sound: quiet hours or not); none yet, or Telegram
    lost it — a new one, remembered for the next edit. False: nothing on his screen and nothing waits."""
    uid = ctx.owner.id
    if uid is not None and msg_id is not None:
        try:
            await acc.main.tg.edit(msg_id, await acc.named_text(text), kb=markup, chat_id=uid)
            await ctx.kv.set(MSG, msg_id)
            return True
        except Exception as exc:  # noqa: BLE001 - gone, too old, the network: a new message instead
            log.warning("the wizard's message of %s was not edited (%s)", log_tag(uid), type(exc).__name__)
    sent, new_id = await deliver(acc, ctx, text, markup, resumed=resumed)
    if new_id is not None:
        await ctx.kv.set(MSG, new_id)
    return sent


async def tell(acc: Access, ctx: AppContext, text: str, markup: InlineKeyboardMarkup | None = None, *,
               resumed: bool) -> bool:
    return (await deliver(acc, ctx, text, markup, resumed=resumed))[0]


async def deliver(acc: Access, ctx: AppContext, text: str, markup: InlineKeyboardMarkup | None = None, *,
                  resumed: bool) -> tuple[bool, int | None]:
    """A new message of the wizard's: at once when he pressed something; after a restart (resumed) in his quiet hours
    it waits them out in the outbox. (False, None): it neither went out nor waits; the id: it went out now."""
    uid = ctx.owner.id
    if uid is None:
        return False, None
    if resumed and in_quiet_hours(ctx.clock.now(), await ctx.kv.get("quiet_hours")):
        _, why = await ctx.notifier.send_why("wizard", await acc.named_text(text), topic="bot", kb=markup)
        return why == "quiet_hours", None
    msg_id = await acc._tell(uid, text, markup=markup)
    return msg_id is not None, msg_id
