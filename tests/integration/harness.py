"""The integration harness: Updates through the production Dispatcher with every middleware (access, QuietTopics,
GroupOutput, InFlight, Usage), a real aiogram Bot on a recording session (the fake Bot API: every outgoing method is
kept, nothing leaves the process) and a scripted GigaChat behind the real LLM facade (redaction, budget, usage).

A scenario speaks as Telegram would: `say` a message (dated by the clock; `reply_to` a message the bot sent quotes
it as Telegram would, `forward_from` makes it a forward), `edit` it, `press` a button (or `press_label`: the button
with that text, under the message as the owner sees it now), `pin` one; then asserts on what would have reached
Telegram (`api`, `api.seen()` — the chat as the owner saw it) and on the bases. `async with live.step(...)` checks
the claim contract (tests/integration/claims.py) on what one step said and changed. Builders here are the only
place that knows aiogram's types, so a scenario reads as the owner's day.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html import unescape
from html.parser import HTMLParser
from typing import Any

from aiogram.methods import TelegramMethod
from aiogram.types import (
    CallbackQuery,
    Chat,
    InlineKeyboardMarkup,
    Message,
    MessageEntity,
    MessageOriginHiddenUser,
    Update,
    User,
)

from planner.llm.base import LLMError
from tests.fakes import BOT_THREAD, CHAT, FEED_THREAD, OWNER, ScriptedLLM
from tests.integration import claims
from tests.tg_session import BOT_USER, RecordingSession

FORUM = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")
SUMMARY, ITMO = 10, 20  # the owner's plan topics in live_env
PLAN_THREADS = (SUMMARY, ITMO)
WHEN = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)  # 12:00 MSK, the conftest clock

# Bot API methods that answer «Message | bool»: the recorder has no default for them
_TRUE_BY_DEFAULT = ("EditMessageText", "EditMessageReplyMarkup", "EditMessageCaption", "SetMessageReaction",
                    "PinChatMessage", "UnpinChatMessage", "DeleteMessage", "AnswerCallbackQuery")

SENDS = ("Send", "Copy", "Forward")


def private(uid: int) -> Chat:
    return Chat(id=uid, type="private")


def plain(html: str | None) -> str:
    """What the owner reads of a sent HTML text: no tags, entities unescaped."""
    return unescape(re.sub(r"<[^>]+>", "", html or ""))


_ENTITY_TAGS = {"b": "bold", "strong": "bold", "i": "italic", "em": "italic", "u": "underline", "ins": "underline",
                "s": "strikethrough", "strike": "strikethrough", "del": "strikethrough", "code": "code",
                "pre": "pre", "a": "text_link", "blockquote": "blockquote", "tg-spoiler": "spoiler"}


class _Entities(HTMLParser):
    """The HTML the bot sent → the text and entities Telegram keeps (offsets in UTF-16 units), so a rebuilt
    message's `html_text` is the bot's HTML again."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text = ""
        self.open: list[tuple[str, int, str | None]] = []
        self.entities: list[MessageEntity] = []

    def _at(self) -> int:
        return len(self.text.encode("utf-16-le")) // 2

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self.text += "\n"
        elif tag in _ENTITY_TAGS:
            self.open.append((tag, self._at(), dict(attrs).get("href")))

    def handle_endtag(self, tag: str) -> None:
        for n in range(len(self.open) - 1, -1, -1):
            if self.open[n][0] == tag:
                _, start, href = self.open.pop(n)
                if self._at() > start:
                    self.entities.append(MessageEntity(type=_ENTITY_TAGS[tag], offset=start,
                                                       length=self._at() - start, url=href))
                return

    def handle_data(self, data: str) -> None:
        self.text += data


def entities_of(html: str) -> tuple[str, list[MessageEntity]]:
    parser = _Entities()
    parser.feed(html or "")
    parser.close()
    return parser.text, sorted(parser.entities, key=lambda e: (e.offset, -e.length))


# --- the fake Bot API: views over what the recording session kept --------------------------------------------


@dataclass
class Posted:
    """A message the bot posted, as it is now: its text (HTML) and keyboard after every edit."""

    msg_id: int
    chat_id: int
    thread_id: int | None
    html: str
    kb: InlineKeyboardMarkup | None
    method: Any


class Api:
    """What would have reached Telegram, grouped the way a scenario asks: sends, edits, deletes, pins, reactions,
    button answers. `mark()` and `since=` look at one step of a scenario only."""

    def __init__(self, session: RecordingSession) -> None:
        self.session = session
        for name in _TRUE_BY_DEFAULT:
            session.responses.setdefault(name, True)
        self.results: dict[int, Any] = {}  # id(method) -> what the fake Telegram answered
        real = session.make_request

        async def remembered(bot: Any, method: TelegramMethod[Any], timeout: int | None = None) -> Any:  # noqa: ASYNC109
            result = await real(bot, method, timeout)
            self.results[id(method)] = result
            return result

        session.make_request = remembered  # type: ignore[method-assign]

    def msg_id(self, method: Any) -> int:
        """The id Telegram gave the message `method` posted."""
        result = self.results[id(method)]
        return result.message_id

    @property
    def calls(self) -> list[TelegramMethod[Any]]:
        return self.session.calls

    def mark(self) -> int:
        return len(self.session.calls)

    def _since(self, since: int) -> list[TelegramMethod[Any]]:
        return self.session.calls[since:]

    def named(self, *names: str, since: int = 0) -> list[Any]:
        return [m for m in self._since(since) if type(m).__name__ in names]

    def sends(self, *, chat: int | None = None, since: int = 0) -> list[Any]:
        """Every message posted (send*, copy, forward), but not a «typing…» action."""
        return [m for m in self._since(since)
                if type(m).__name__.startswith(SENDS) and type(m).__name__ != "SendChatAction"
                and (chat is None or getattr(m, "chat_id", None) == chat)]

    def texts(self, *, chat: int | None = None, thread: int | None | str = "any", since: int = 0) -> list[str]:
        return [getattr(m, "text", None) or getattr(m, "caption", None) or "" for m in self.sends(chat=chat,
                                                                                                    since=since)
                if thread == "any" or getattr(m, "message_thread_id", None) == thread]

    def edits(self, *, since: int = 0) -> list[Any]:
        return self.named("EditMessageText", "EditMessageReplyMarkup", "EditMessageCaption", since=since)

    def deletes(self, *, since: int = 0) -> list[Any]:
        return self.named("DeleteMessage", "DeleteMessages", since=since)

    def pins(self, *, since: int = 0) -> list[Any]:
        return self.named("PinChatMessage", "UnpinChatMessage", "UnpinAllChatMessages", since=since)

    def reactions(self, *, since: int = 0) -> list[tuple[int, str]]:
        return [(m.message_id, r.emoji) for m in self.named("SetMessageReaction", since=since)
                for r in (m.reaction or [])]

    def answers(self, *, since: int = 0) -> list[str | None]:
        """The toasts of pressed buttons (None: answered without one)."""
        return [m.text for m in self.named("AnswerCallbackQuery", since=since)]

    def in_threads(self, threads: tuple[int, ...], *, since: int = 0) -> list[Any]:
        return [m for m in self.sends(since=since) if getattr(m, "message_thread_id", None) in threads]

    # --- the chat as the owner sees it ---

    def _walk(self, since: int = 0) -> tuple[dict[int, Posted], list[claims.Shown]]:
        """Every posted message as it is now, and what the calls from `since` on showed, in order."""
        posted: dict[int, Posted] = {}
        shown: list[claims.Shown] = []
        for n, m in enumerate(self.session.calls):
            name = type(m).__name__
            seen: claims.Shown | None = None
            if name.startswith(SENDS) and name != "SendChatAction" and id(m) in self.results:
                html = getattr(m, "text", None) or getattr(m, "caption", None) or ""
                kb = m.reply_markup if isinstance(getattr(m, "reply_markup", None), InlineKeyboardMarkup) else None
                msg_id = self.results[id(m)].message_id
                posted[msg_id] = Posted(msg_id, getattr(m, "chat_id", CHAT), getattr(m, "message_thread_id", None),
                                        html, kb, m)
                seen = claims.Shown("send", plain(html), msg_id=msg_id)
            elif name in ("EditMessageText", "EditMessageCaption"):
                html = getattr(m, "text", None) or getattr(m, "caption", None) or ""
                was = posted.get(m.message_id)
                old = plain(was.html) if was is not None else None
                if was is not None:
                    was.html, was.kb = html, m.reply_markup
                seen = claims.Shown("edit", plain(html), msg_id=m.message_id, before=old)
            elif name == "EditMessageReplyMarkup":
                if (was := posted.get(m.message_id)) is not None:
                    was.kb = m.reply_markup
            elif name == "AnswerCallbackQuery" and m.text:
                seen = claims.Shown("toast", m.text)
            elif name == "SetMessageReaction":
                seen = claims.Shown("react", " ".join(r.emoji for r in m.reaction or []), msg_id=m.message_id)
            if seen is not None and n >= since:
                shown.append(seen)
        return posted, shown

    def shown(self, *, since: int = 0) -> list[claims.Shown]:
        return self._walk(since)[1]

    def seen(self, *, since: int = 0) -> list[str]:
        """What the owner saw, in order: a send as its text, an edit as «✎ text», a toast as «toast: text», a
        reaction as «react 👌» (tags stripped)."""
        return [s.line for s in self.shown(since=since)]

    def posted(self) -> dict[int, Posted]:
        return self._walk()[0]

    def as_message(self, target: Any) -> Message:
        """The bot's message `target` (a recorded send, or its id) as Telegram would hand it back now: its id,
        text with entities, keyboard and thread — what a reply quotes and what a pressed button sits under."""
        msg_id = target if isinstance(target, int) else self.msg_id(target)
        now = self.posted()[msg_id]
        text, entities = entities_of(now.html)
        chat = FORUM if now.chat_id == CHAT else private(now.chat_id)
        kw = {"message_thread_id": now.thread_id, "is_topic_message": True} if chat.is_forum and now.thread_id \
            else {}
        return Message(message_id=msg_id, date=WHEN, chat=chat, from_user=BOT_USER, text=text,
                       entities=entities or None, reply_markup=now.kb, **kw)


def buttons(method: Any) -> list[str]:
    kb = getattr(method, "reply_markup", None)
    if not isinstance(kb, InlineKeyboardMarkup):
        return []
    return [b.callback_data or "" for row in kb.inline_keyboard for b in row]


def labels(kb: InlineKeyboardMarkup | None) -> list[str]:
    return [b.text for row in (kb.inline_keyboard if kb else []) for b in row]


def has_card(api: Api, *, since: int = 0) -> bool:
    """An intake card («c:…» buttons) was shown anywhere."""
    return any(b.startswith("c:") for m in [*api.sends(since=since), *api.edits(since=since)] for b in buttons(m))


# --- the fake GigaChat: answers by a script ----------------------------------------------------------------


class Script:
    """GigaChat by a script, one queue per task: each call takes the next answer (a dict, or a callable of the
    content), the last one repeats. A task with no script fails as a real outage would (LLMError), so a scenario
    that reached the model unexpectedly shows up as the bot's failure path, not a silent pass.

    `strict(task, …)`: each answer is used once; a call past them, or of a task never scripted, is a problem
    `problems()` reports (Live.step fails on it), as is an answer left unused."""

    def __init__(self, llm: ScriptedLLM) -> None:
        self.llm = llm
        self.queues: dict[str, list[Any]] = {}
        self.strict_tasks: set[str] = set()
        self.unexpected: list[str] = []

    def on(self, task: str, *answers: Any) -> Script:
        self.queues[task] = list(answers)
        self.llm.responses[task] = self._answer(task)
        return self

    def strict(self, task: str, *answers: Any) -> Script:
        self.queues[task] = list(answers)
        self.strict_tasks.add(task)
        self.llm.responses[task] = self._answer(task)
        return self

    def _answer(self, task: str) -> Callable[[Any], dict[str, Any]]:
        def answer(content: Any) -> dict[str, Any]:
            queue = self.queues[task]
            if not queue:
                if task in self.strict_tasks:
                    self.unexpected.append(task)
                raise LLMError(f"the script for {task} ran out")
            step = queue.pop(0) if len(queue) > 1 or task in self.strict_tasks else queue[0]
            return step(content) if callable(step) else dict(step)

        return answer

    def leftover(self) -> dict[str, int]:
        """The strict answers no call took."""
        return {task: len(self.queues[task]) for task in sorted(self.strict_tasks) if self.queues[task]}

    def problems(self, *, since: int = 0) -> list[str]:
        """What a strict script saw go wrong in the calls from `since` on: a call past the script, a task no
        script covers (parse is answered by its rules), an answer left unused."""
        if not self.strict_tasks:
            return []
        found = [f"the model was asked for {task} once more than scripted" for task in self.unexpected]
        found += [f"the model was asked for {task}, which no script covers"
                  for task, _, _ in self.llm.calls[since:] if task not in self.queues and task != "parse"]
        found += [f"{n} scripted answer(s) for {task} were never asked for" for task, n in self.leftover().items()]
        self.unexpected.clear()
        return found

    def asked(self, task: str | None = None) -> list[str]:
        """The tasks the code asked the model for, in order (or the contents of one task)."""
        if task is None:
            return [t for t, _, _ in self.llm.calls]
        return [str(c) for t, _, c in self.llm.calls if t == task]

    def seen(self) -> str:
        """Everything the provider got: system prompts and contents (for «never leaks» checks)."""
        return "\n".join(f"{r.system}\n{r.content}" for r in self.llm.requests)


# The assistant's answer in the owner's chat: its schema's fields, nothing to do unless a scenario says so.
NONE = {"text": "", "action": "none", "action_arg": "", "tool": "none", "tool_query": "", "tool_topic": "",
        "tool_from": "", "tool_to": "", "capture": "no", "capture_topic": "", "capture_lines": ""}


def says(text: str = "", **fields: Any) -> dict[str, Any]:
    return {**NONE, "text": text, **fields}


def news(lines: str, topic: str = "summary", text: str = "") -> dict[str, Any]:
    """The assistant recognised news to record (asks_capture)."""
    return says(text, capture="yes", capture_topic=topic, capture_lines=lines)


# --- Telegram updates ----------------------------------------------------------------------------------------


@dataclass
class Step:
    """One step of a scenario under the claim contract: what the owner said in it, what the bot showed and how
    the base changed (filled when the step ends)."""

    label: str
    mark: int
    asked: list[str] = field(default_factory=list)
    replied: list[int] = field(default_factory=list)
    about: set[int] = field(default_factory=set)
    shown: list[claims.Shown] = field(default_factory=list)
    diff: claims.Diff | None = None

    @property
    def seen(self) -> list[str]:
        return [s.line for s in self.shown]


class Live:
    """One bot process: the env of tests.fakes.live_env plus the update builders."""

    def __init__(self, env: Any) -> None:
        self.env = env
        self.ctx = env.ctx
        self.bot = env.bot
        self.dp = env.dp
        self.clock = env.clock
        self.llm: ScriptedLLM = env.llm
        self.api = Api(env.session)
        self.gpt = Script(env.llm)
        self.n = 0
        self.next_msg = 5000
        self.current: Step | None = None

    async def with_feed(self) -> Live:
        await self.ctx.topics.upsert(FEED_THREAD, "лента")
        return self

    def _msg_id(self, msg_id: int | None) -> int:
        if msg_id is not None:
            return msg_id
        self.next_msg += 1
        return self.next_msg

    def _quoted(self, reply_to: Any, chat: Chat, thread: int | None, kw: dict[str, Any]) -> Message:
        """What a reply quotes: a message of the bot as Telegram has it now (a recorded send or its id), the
        given Message, or a stub «📌» for an id the bot never sent here."""
        if isinstance(reply_to, Message):
            return reply_to
        if not isinstance(reply_to, int) or reply_to in self.api.posted():
            return self.api.as_message(reply_to)
        return Message(message_id=reply_to, date=WHEN, chat=chat, from_user=BOT_USER, text="📌", **(
            {"message_thread_id": thread, "is_topic_message": True} if "message_thread_id" in kw else {}))

    def message(self, text: str, *, chat: Chat = FORUM, thread: int | None = BOT_THREAD, user: int = OWNER,
                name: str = "P", msg_id: int | None = None, reply_to: Any = None,
                entities: list[MessageEntity] | None = None, from_bot: bool = False, when: datetime | None = None,
                forward_from: str | None = None) -> Message:
        """A message dated by the clock (or `when`); `forward_from` makes it a forward of that sender's."""
        kw: dict[str, Any] = {}
        if chat.type != "private" and chat.is_forum and thread is not None:
            kw.update(message_thread_id=thread, is_topic_message=True)
        if reply_to is not None:
            kw["reply_to_message"] = self._quoted(reply_to, chat, thread, kw)
        date = when or self.clock.now()
        if forward_from is not None:
            kw["forward_origin"] = MessageOriginHiddenUser(type="hidden_user", date=date - timedelta(minutes=1),
                                                          sender_user_name=forward_from)
        author = BOT_USER if from_bot else User(id=user, is_bot=False, first_name=name)
        return Message(message_id=self._msg_id(msg_id), date=date, chat=chat, from_user=author, text=text,
                       entities=entities, **kw)

    async def feed(self, update_kind: str, value: Any) -> None:
        self.n += 1
        await self.dp.feed_update(self.bot, Update(update_id=self.n, **{update_kind: value}))

    async def say(self, text: str, **kw: Any) -> Message:
        msg = self.message(text, **kw)
        if self.current is not None:
            self.current.asked.append(text)
            if msg.reply_to_message is not None:
                self.current.replied.append(msg.reply_to_message.message_id)
        await self.feed("message", msg)
        return msg

    async def forward(self, text: str, origin: str, **kw: Any) -> Message:
        """He forwards `origin`'s message into the chat."""
        return await self.say(text, forward_from=origin, **kw)

    async def edit(self, msg: Message, text: str, *, entities: list[MessageEntity] | None = None) -> Message:
        edited = msg.model_copy(update={"text": text, "entities": entities,
                                        "edit_date": int(self.clock.now().timestamp()) + 60})
        if self.current is not None:
            self.current.asked.append(text)
        await self.feed("edited_message", edited)
        return edited

    async def pin(self, msg: Message, *, user: int = OWNER) -> None:
        """The owner pins `msg`: Telegram sends the service message «закрепил сообщение» with msg inside."""
        kw = {"message_thread_id": msg.message_thread_id, "is_topic_message": True} if msg.is_topic_message else {}
        service = Message(message_id=self._msg_id(None), date=self.clock.now(), chat=msg.chat,
                          from_user=User(id=user, is_bot=False, first_name="P"), pinned_message=msg, **kw)
        await self.feed("message", service)

    async def _callback(self, shown: Message, data: str, user: int) -> None:
        self.n += 1
        query = CallbackQuery(id=str(self.n), from_user=User(id=user, is_bot=False, first_name="X"),
                              chat_instance="c", message=shown, data=data)
        await self.dp.feed_update(self.bot, Update(update_id=self.n, callback_query=query))

    async def press(self, data: str, *, under: int, chat: Chat = FORUM, thread: int | None = BOT_THREAD,
                    user: int = OWNER, text: str = "…") -> None:
        """A button with `data` under the bot's message `under`, pressed by `user`."""
        kw = {"message_thread_id": thread, "is_topic_message": True} if chat.is_forum and thread else {}
        shown = Message(message_id=under, date=WHEN, chat=chat, from_user=BOT_USER, text=text, **kw)
        await self._callback(shown, data, user)

    async def press_label(self, label: str, *, under: Any = None, user: int = OWNER) -> Message:
        """The button whose text is (or starts with) `label`, under the newest message that shows it now (or
        under `under`: a recorded send or its id), pressed through the dispatcher on that message as Telegram
        holds it — its text, entities and whole keyboard. Returns that message."""
        posted = self.api.posted()
        wanted = None if under is None else under if isinstance(under, int) else self.api.msg_id(under)
        for msg_id in sorted(posted, reverse=True):
            if wanted is not None and msg_id != wanted:
                continue
            kb = posted[msg_id].kb
            button = next((b for row in (kb.inline_keyboard if kb else []) for b in row
                           if b.text == label or b.text.startswith(label)), None)
            if button is not None and button.callback_data:
                shown = self.api.as_message(msg_id)
                if self.current is not None:  # what he agreed to: «Перенести? … → на вт, 27 окт»
                    self.current.replied.append(msg_id)
                    if "→" in (shown.text or "") and not button.text.startswith("✖"):
                        self.current.asked.append((shown.text or "").rsplit("→", 1)[1])
                await self._callback(shown, button.callback_data, user)
                return shown
        shown_now = {i: labels(p.kb) for i, p in posted.items() if p.kb}
        raise AssertionError(f"no button «{label}» on screen; buttons now: {shown_now}")

    @asynccontextmanager
    async def step(self, label: str = "", *, about: Any = ()) -> AsyncIterator[Step]:
        """One step under the claim contract (tests/integration/claims.py): the base is read before and after,
        and on exit what the bot showed is checked against what changed (R1 a change claim is in the journal,
        R2 a no-op claim changed nothing and what he named holds, R3 a proposal changed nothing, R5 no silent
        change), plus a strict script's problems. about: the items the step is about (an Item, an id or several),
        besides those its texts name and those of the receipts he replied to."""
        ids = about if isinstance(about, list | tuple | set) else [about]
        step = Step(label, self.api.mark(), about={int(getattr(i, "id", i)) for i in ids})
        calls = len(self.llm.calls)
        before = await claims.snapshot(self.ctx)
        self.current = step
        try:
            yield step
        finally:
            self.current = None
        after = await claims.snapshot(self.ctx)
        step.shown = self.api.shown(since=step.mark)
        step.diff = claims.diff(before, after)
        step.about |= set(await claims.receipt_items(self.ctx, step.replied))
        problems = claims.check(before, after, step.shown, asked=step.asked, about=step.about,
                                today=self.clock.today(), tz=self.clock.tz)
        problems += self.gpt.problems(since=calls)
        if problems:
            chat = "\n".join(f"  {line}" for line in step.seen) or "  (nothing)"
            raise AssertionError(f"step «{label or ' / '.join(step.asked)}»:\n- " + "\n- ".join(problems)
                                 + f"\nthe bot showed:\n{chat}\nthe base: {step.diff}")

    def last_send(self, *, since: int = 0) -> Any:
        sends = self.api.sends(since=since)
        assert sends, "nothing was sent"
        return sends[-1]

    async def usage(self) -> list[tuple[str, str]]:
        rows = await self.ctx.db.fetchall("SELECT kind, key FROM usage_events ORDER BY id")
        return [(r["kind"], r["key"]) for r in rows]


__all__ = ["BOT_THREAD", "CHAT", "FEED_THREAD", "FORUM", "ITMO", "NONE", "OWNER", "PLAN_THREADS", "SUMMARY", "Api",
           "Live", "Script", "Step", "buttons", "entities_of", "has_card", "labels", "news", "plain", "private",
           "says"]
