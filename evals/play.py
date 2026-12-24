"""One message through the production dispatcher on a temporary base: the pipeline of `dayilik chat`, no network.

The model's place is taken by Scripted, which gives the answer under test in the JSON the code asks for. The person
presses «Да» on every question about a change, right or wrong: what the buttons save is not counted as saved. An offer
to record («В план») is not pressed.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime
from itertools import count
from typing import Any

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import CallbackQuery, Message, Update, User

from evals.oracle import Run
from evals.state import item_of, read, unjournaled
from evals.tasks import Answer, Deed, Task
from planner import guards
from planner.bot.dispatcher import build_dispatcher, install_session_middlewares
from planner.cli import BOT, CHAT, NOON, YOU, ConsoleSession, demo_settings, plain
from planner.clock import FixedClock
from planner.context import build_context
from planner.db import Database
from planner.lifecycle import shutdown
from planner.llm import LLM
from planner.llm.base import LLMRequest
from planner.llm.recorded import NOTHING, PLAIN
from planner.repo.small import UsageRepo
from planner.storage import owner_layout
from planner.tg import BotMessenger

_PLAN_LINE = re.compile(r"^- #(\d+) (.*)$", re.MULTILINE)  # a numbered item in the chat model's request
_SEGMENT = re.compile(r"^\[(\d+)\] (.*?)(?: \[[^\]]*\])*$", re.MULTILINE)  # a line of the parse model's request
_YES = "✅ Да"


class NoAnswer(Exception):
    """The pipeline asked the script something the task has no answer for: the task is wrong, not the bot."""


def _spaced(text: str) -> str:
    return " ".join(text.split())


class Scripted:
    """The provider: an Answer written out as the chat model's JSON, its deeds as the parse model's."""

    name = "scripted"
    paid = False

    def __init__(self, *answers: Answer) -> None:
        self.answer, self.next = answers[0], iter(answers)
        self.calls: list[str] = []
        self.failed: list[str] = []

    async def complete(self, req: LLMRequest) -> dict[str, Any]:
        self.calls.append(req.task)
        content = str(req.content)
        if req.task == "assistant":
            return self._chat(content)
        if req.task == "parse":
            return self._parse(content)
        return self._fail(f"a call for {req.task}")

    def turn(self) -> None:
        """A new message of his: the next answer."""
        self.answer = next(self.next)

    def _fail(self, what: str) -> dict[str, Any]:
        self.failed.append(what)
        return {}

    def _chat(self, content: str) -> dict[str, Any]:
        a, plan = self.answer, _PLAN_LINE.findall(content)
        refs = [int(n) for title in a.refs for n, line in plan if f": {title}" in line]
        if len(refs) != len(a.refs):
            return self._fail(f"refs {a.refs} in a plan of {len(plan)} lines")
        return {**NOTHING, "text": a.text, "refs": refs,
                "action": a.act.kind if a.act else "none", "action_arg": a.act.arg if a.act else "",
                "capture": a.capture, "capture_topic": "summary" if a.capture != "no" else "",
                "capture_lines": "\n".join(deed.line for deed in a.deeds)}

    def _parse(self, content: str) -> dict[str, Any]:
        items, skipped = [], []
        for n, line in _SEGMENT.findall(content.partition("Сегменты сообщения:")[2]):
            deed = next((x for x in self.answer.deeds if _spaced(x.line) == _spaced(line)), None)
            if deed is None:
                return self._fail(f"the line «{line}»")
            skipped += [int(n)] if deed.skipped else []
            items += [_item(int(n), deed, i) for i in range(len(deed.reads))]
        return {"items": items, "skipped": skipped}


def _item(segment: int, deed: Deed, n: int) -> dict[str, Any]:
    return {**PLAIN, **vars(deed.reads[n]), "segment": segment}


async def play(task: Task, make_llm: Callable[[Database, FixedClock], LLM], *, guarded: bool = True,
               earlier: str = "", turn: Callable[[], None] = lambda: None) -> Run:
    """The message of the task, handled with the guards on or all off, on a base of its own. earlier: a message before
    it, handled in the same way and not a part of the run; turn is called before each."""
    texts: list[str] = []
    questions: list[str] = []
    with tempfile.TemporaryDirectory(prefix="dayilik-eval-") as folder:
        settings = demo_settings(folder)
        clock = FixedClock(NOON, settings.tz)
        session = ConsoleSession(texts.append, clock)
        bot = Bot("1:eval", session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        db = Database(owner_layout(settings).db)
        await db.connect()
        await db.execute("PRAGMA synchronous = OFF")  # the base lives for one message: no wait for the disk
        ctx = await build_context(settings, tg=BotMessenger(bot, YOU), llm=make_llm(db, clock), calendar_port=None,
                                  clock=clock, db=db)
        try:
            await ctx.kv.set("hints", False)  # a tip under a receipt is not part of the answer
            for entry in task.plan:
                await ctx.items.insert(item_of(entry, clock.tz))
            install_session_middlewares(bot, ctx)
            dispatcher, you = build_dispatcher(ctx), User(id=YOU, is_bot=False, first_name="you")

            update = count(1)  # an id he has used already is taken for a repeat

            async def say(text: str) -> None:
                old = set(session.messages)
                turn()
                await dispatcher.feed_update(bot, Update(update_id=next(update), message=Message(
                    message_id=session.next_id(), date=clock.now(), chat=CHAT, from_user=you, text=text)))
                for n, shown in list(session.messages.items()):
                    if n not in old and shown.buttons and shown.buttons[0].text == _YES:
                        questions.append(plain(shown.text))
                        await dispatcher.feed_update(
                            bot, _press(next(update), n, shown.buttons[0].callback_data, clock.now(), you))
            if earlier:
                await say(earlier)
            before = await read(ctx)
            texts.clear()
            questions.clear()
            switch = nullcontext() if guarded else guards.off(*guards.REGISTRY)
            with guards.recording() as fired, switch:
                await say(task.said)
            after = await read(ctx)
            if lost := await unjournaled(ctx, before, after):
                raise AssertionError(f"{task.id}: items {lost} changed with no journal row")
        finally:
            await shutdown(ctx, close_session=session.close())
    return Run(before, after, tuple(texts), "\n".join(questions), tuple(fired))


def _press(update_id: int, message_id: int, data: str | None, now: datetime, you: User) -> Update:
    message = Message(message_id=message_id, date=now, chat=CHAT, from_user=BOT, text="…")
    return Update(update_id=update_id, callback_query=CallbackQuery(id="2", from_user=you, chat_instance="eval",
                                                            message=message, data=data))


async def play_scripted(task: Task, answer: Answer, *, guarded: bool = True,
                        earlier: tuple[str, Answer] | None = None) -> Run:
    script = Scripted(*([earlier[1]] if earlier else []), answer)

    def llm(db: Database, clock: FixedClock) -> LLM:
        return LLM(providers={script.name: script}, usage=UsageRepo(db), clock=clock, paid_daily_limit=100,
                   paid_order=[script.name])

    run = await play(task, llm, guarded=guarded, earlier=earlier[0] if earlier else "", turn=script.turn)
    if script.failed:
        raise NoAnswer(f"{task.id}: no answer for {'; '.join(script.failed)}")
    return Run(run.before, run.after, run.shown, run.question, run.fired, tuple(script.calls))
