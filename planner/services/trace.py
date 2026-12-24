"""The way of one message: what the model was asked and gave back, what the guards changed, what was asked with a
button, the journal rows and the replies.

It is put together from what each part records about itself (guards.changes, llm observed, journal written) and from
the messages the bot sends; the pipeline is as it was. Kept for the owner alone, /why being his (and for
`dayilik trace`), in memory only: the last KEPT, none older than KEEP_FOR; no table, no log line with his words. A
failure here never reaches the message."""

from __future__ import annotations

import logging
import re
from collections import deque
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html import unescape
from typing import TYPE_CHECKING, Any

from aiogram.types import InlineKeyboardMarkup

from planner import guards
from planner.llm.base import Call, observed
from planner.repo.journal import JournalEntry, JournalRepo, written
from planner.topics import PLAN_POST

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

KEPT = 50
KEEP_FOR = timedelta(hours=24)  # no message is held past a day
_TRACES = "trace:kept"  # in ctx.extras
_SENT: ContextVar[list[Sent] | None] = ContextVar("trace_sent", default=None)
_HEARD: ContextVar[list[Trace] | None] = ContextVar("trace_heard", default=None)


@dataclass(frozen=True)
class Sent:
    """A message of the bot, sent or edited while the message was handled: its text without tags."""

    chat_id: int
    msg_id: int
    text: str
    buttons: tuple[tuple[str, str], ...] = ()  # (label, callback data)
    edited: bool = False

    @property
    def asks(self) -> bool:
        """It waits for his word: «Да / Нет», or «В план»."""
        data = [d for _, d in self.buttons]
        yes = any(d.startswith("ia:") and d.endswith(":n") for d in data)
        return yes or any(d.startswith("cap:") and d.endswith(":add") for d in data)


@dataclass
class Trace:
    at: datetime
    chat_id: int
    msg_id: int
    said: str
    calls: list[Call] = field(default_factory=list)
    fired: list[guards.Change] = field(default_factory=list)
    rows: list[JournalEntry] = field(default_factory=list)
    sent: list[Sent] = field(default_factory=list)
    pressed: list[str] = field(default_factory=list)  # the buttons he pressed under it
    executed: list[str] = field(default_factory=list)  # the actions his «Да» applied

    def asked(self) -> list[Sent]:
        return [s for s in self.sent if s.asks and not s.edited]

    def replies(self) -> list[str]:
        """What he was told besides the questions; of an edited question, only what was added under it."""
        questions = {s.msg_id: s.text for s in self.asked()}
        told = (s.text.removeprefix(questions.get(s.msg_id, "")).strip() for s in self.sent
                if s.edited or not s.asks)
        return [t for t in told if t]


def is_his(ctx: AppContext, user_id: int, chat: Any) -> bool:
    """The person's own message in his own chats: never another's in the groupmates' chat the owner's context
    serves."""
    return user_id == ctx.owner.id and (chat.type == "private" or ctx.owner.in_planner(chat.id))


def kept(ctx: AppContext) -> deque[Trace]:
    """The traces still young enough: the old ones go at every reading and writing."""
    traces = ctx.extras.setdefault(_TRACES, deque(maxlen=KEPT))
    if any(_old(ctx, t) for t in traces):
        young = [t for t in traces if not _old(ctx, t)]
        traces.clear()
        traces.extend(young)
    return traces


def _old(ctx: AppContext, trace: Trace) -> bool:
    return ctx.clock.now() - trace.at >= KEEP_FOR


def find(ctx: AppContext, chat_id: int, msg_id: int) -> Trace | None:
    """The trace of his message or of a message of the bot that answered it."""
    for trace in reversed(kept(ctx)):
        if trace.chat_id == chat_id and (trace.msg_id == msg_id or any(s.msg_id == msg_id for s in trace.sent)):
            return trace
    return None


def _new(ctx: AppContext, chat_id: int, msg_id: int, said: str) -> Trace:
    return Trace(ctx.clock.now(), chat_id, msg_id, said)


def started(ctx: AppContext, chat_id: int, msg_id: int, said: str) -> Trace | None:
    """A trace of a new message; None for anyone but the owner, who alone could read it."""
    try:
        if not ctx.runs_instance:
            return None
        return _new(ctx, chat_id, msg_id, said)
    except Exception as exc:  # noqa: BLE001 - the type only: the text of an error may quote him
        log.warning("a trace was not started: %s", type(exc).__name__)
        return None


@contextmanager
def heard() -> Iterator[list[Trace]]:
    """Inside: every trace kept is also given here (`dayilik trace`)."""
    traces: list[Trace] = []
    token = _HEARD.set(traces)
    try:
        yield traces
    finally:
        _HEARD.reset(token)


@asynccontextmanager
async def following(ctx: AppContext, trace: Trace, *, pressed: tuple[str, str] | None = None) -> AsyncIterator[None]:
    """Inside: what happens is collected into `trace`. pressed: (label, data) of the button that continues it."""
    sent: list[Sent] = []
    token = _SENT.set(sent)
    try:
        with guards.changes() as fired, observed() as calls, written() as ids:
            try:
                yield
            finally:
                try:
                    await _collect(ctx, trace, calls, fired, ids, sent, pressed)
                except Exception as exc:  # noqa: BLE001 - a trace is never worth his message
                    log.warning("a trace was not kept: %s", type(exc).__name__)
    finally:
        _SENT.reset(token)


async def _collect(ctx: AppContext, trace: Trace, calls: list[Call], fired: list[guards.Change],
                   ids: list[tuple[JournalRepo, int]], sent: list[Sent], pressed: tuple[str, str] | None) -> None:
    trace.calls += [c for c in calls if c.by is ctx.llm]  # the person's own model and base, nobody else's
    trace.fired += fired
    trace.rows += await ctx.journal.rows([i for journal, i in ids if journal is ctx.journal])
    trace.sent += [s for s in sent if s.chat_id == trace.chat_id]
    if pressed is not None:
        label, data = pressed
        trace.pressed.append(label)
        if action := re.fullmatch(r"ia:(\d+):y", data):
            row = await ctx.db.fetchone("SELECT kind, state FROM chat_actions WHERE id = ?", (int(action[1]),))
            if row is not None and row["state"] == "done":
                trace.executed.append(row["kind"])
    if not (trace.calls or trace.sent or trace.rows):
        return  # nothing answered it: a message in a topic the bot only reads
    if not _old(ctx, trace) and not any(t is trace for t in kept(ctx)):
        kept(ctx).append(trace)
    if (traces := _HEARD.get()) is not None and not any(t is trace for t in traces):
        traces.append(trace)


def note_sent(method: Any, result: Any) -> None:
    """A Bot API call that went through (bot/trace.TraceSends)."""
    sent = _SENT.get()
    if sent is None or PLAN_POST.get() is not None:  # the board's own message is no answer
        return
    name = type(method).__name__
    edited = name in ("EditMessageText", "EditMessageCaption")
    if not edited and (not name.startswith("Send") or name == "SendChatAction"):
        return
    html = getattr(method, "text", None) or getattr(method, "caption", None) or ""
    markup = getattr(method, "reply_markup", None)
    rows = markup.inline_keyboard if isinstance(markup, InlineKeyboardMarkup) else []
    sent.append(Sent(method.chat_id, method.message_id if edited else result.message_id,
                     unescape(re.sub(r"<[^>]+>", "", html)),
                     tuple((b.text, b.callback_data) for row in rows for b in row if b.callback_data), edited))
