"""Test doubles for the Telegram port and the LLM, plus a context builder."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from importlib import import_module
from types import SimpleNamespace
from typing import Any, Callable

from aiogram import Bot
from aiogram.types import Update

from planner.bot.dispatcher import build_dispatcher
from planner.cal.client import FakeCalendar
from planner.config import Settings
from planner.context import AppContext, build_context
from planner.clock import Clock
from planner.db import Database
from planner.features import load_features
from planner.features.base import Feature
from planner.llm.base import LLM, LLMError, LLMRequest
from planner.repo.small import UsageRepo
from planner.models import IncomingMessage
from planner.settings import SettingSpec

CHAT = -1001234567890
OWNER = 1
# A student's abbreviations of his subjects, as /glossary keeps them.
GLOSSARY = {
    "яз": "Общее языкознание",
    "вычгем": "Вычислительная геометрия",
    "вч гем": "Вычислительная геометрия",
    "теорвер": "Теория вероятностей и временные ряды",
    "рядам": "Теория вероятностей и временные ряды",
    "стата": "Математическая статистика",
    "истмуз": "История музыки",
    "музей": "Музейное дело",
    "museum": "Музейное дело",
    "англ": "English / Английский язык",
    "кр": "контрольная работа",
    "дз": "домашнее задание",
    "лаба": "лабораторная работа",
    "клк": "коллоквиум",
    "системка": "Системное программирование",
    "ряды": "Теория вероятностей и временные ряды",
}


@dataclass
class Sent:
    msg_id: int
    chat_id: int
    thread_id: int | None
    text: str
    kb: Any
    reply_to: int | None
    edits: int = 0

    def buttons(self) -> list[str]:
        rows = getattr(self.kb, "inline_keyboard", None) or []
        return [b.callback_data for row in rows for b in row]


class FakeMessenger:
    def __init__(self, chat_id: int = CHAT) -> None:
        self.chat_id: int | None = chat_id  # the Messenger protocol: None until PLANNER_CHAT_ID is set
        self.next_id = 1000
        self.sent: list[Sent] = []
        self.messages: dict[int, Sent] = {}
        self.copies: list[tuple[int, int, int | None, int]] = []
        self.deleted: list[int] = []
        self.files: dict[str, bytes] = {}
        self.reactions: list[tuple[int, str]] = []
        self.pinned_message = None
        self.pins: list[tuple[int, int | None]] = []  # (msg id, chat) of the bot's own pins
        self.unpins: list[tuple[int, int | None]] = []
        self.photos: list[bytes] = []
        self.documents: list[tuple[str, bytes]] = []  # (filename, data); the caption is a Sent with the same id
        self.clips: list[tuple[str, str, int | None]] = []
        self.sticker_sets: dict[str, list[str]] = {}
        self.stickers: list[tuple[str, int | None, int | None]] = []
        self.commands: dict[int, list[tuple[str, str]]] = {}  # chat -> its «/» menu
        self._failures: list[tuple[str, BaseException]] = []

    def fail_next(self, method: str, exc: BaseException) -> None:
        """The next call of `method` ("send", "edit", ...) raises exc, e.g. a real TelegramForbiddenError,
        TelegramBadRequest or TelegramRetryAfter (see telegram_error)."""
        self._failures.append((method, exc))

    def _fail(self, method: str) -> None:
        for n, (wanted, exc) in enumerate(self._failures):
            if wanted == method:
                del self._failures[n]
                raise exc

    def _new_id(self) -> int:
        self.next_id += 1
        return self.next_id

    async def send(self, text, *, thread_id=None, kb=None, reply_to=None, chat_id=None) -> int:
        self._fail("send")
        rec = Sent(self._new_id(), chat_id or self.chat_id, thread_id, text, kb, reply_to)
        self.sent.append(rec)
        self.messages[rec.msg_id] = rec
        return rec.msg_id

    async def sticker_set(self, name) -> list[str]:
        if name not in self.sticker_sets:
            raise RuntimeError("STICKERSET_INVALID")
        return list(self.sticker_sets[name])

    async def send_sticker(self, file_id, *, thread_id=None, chat_id=None) -> int:
        self._fail("send_sticker")
        self.stickers.append((file_id, chat_id, thread_id))
        return self._new_id()

    async def send_clip(self, kind, file_id, *, thread_id=None, chat_id=None) -> int:
        self._fail("send_clip")
        self.clips.append((kind, file_id, thread_id))
        return self._new_id()

    async def send_document(self, data, filename, *, caption="", thread_id=None, reply_to=None, chat_id=None) -> int:
        self._fail("send_document")
        self.documents.append((filename, data))
        return await self.send(caption, thread_id=thread_id, reply_to=reply_to, chat_id=chat_id)

    async def send_photo(self, photo, *, caption="", thread_id=None, chat_id=None, kb=None,
                         filename="month.png") -> int:
        self._fail("send_photo")
        self.photos.append(photo)
        return await self.send(caption, thread_id=thread_id, chat_id=chat_id, kb=kb)

    async def send_animation(self, animation, *, caption="", thread_id=None, chat_id=None, kb=None,
                             filename="animation.mp4") -> int:
        self._fail("send_animation")
        return await self.send(caption, thread_id=thread_id, chat_id=chat_id, kb=kb)

    async def edit(self, msg_id, text, *, kb=None, chat_id=None) -> None:
        self._fail("edit")
        rec = self.messages[msg_id]
        rec.text = text
        rec.kb = kb
        rec.edits += 1

    async def copy(self, from_chat_id, msg_id, *, thread_id=None, chat_id=None) -> int:
        self._fail("copy")
        new_id = self._new_id()
        self.copies.append((from_chat_id, msg_id, thread_id, new_id))
        return new_id

    async def delete(self, msg_id, *, chat_id=None) -> None:
        self._fail("delete")
        self.deleted.append(msg_id)

    async def pin(self, msg_id, *, chat_id=None) -> bool:
        self._fail("pin")
        self.pins.append((msg_id, chat_id or self.chat_id))
        return True

    async def unpin(self, msg_id, *, chat_id=None) -> None:
        self._fail("unpin")
        self.unpins.append((msg_id, chat_id or self.chat_id))

    async def get_pinned(self, *, chat_id=None):
        """Tests set an aiogram Message; the port hands out the same DTO BotMessenger builds."""
        from planner.tg import pinned_from

        return pinned_from(self.pinned_message) if self.pinned_message is not None else None

    async def react(self, msg_id, emoji, *, chat_id=None) -> None:
        self._fail("react")
        self.reactions.append((msg_id, emoji))

    async def download(self, file_id) -> bytes:
        return self.files[file_id]

    async def set_commands(self, commands, *, chat_id) -> None:
        self._fail("set_commands")
        self.commands[chat_id] = list(commands)

    def cards(self) -> list[Sent]:
        return [s for s in self.sent if any(b.startswith("c:") for b in s.buttons())]


_SEG_RE = re.compile(r"^\[(\d+)\] (.+?)(?: \[(?:день плана|заголовок|зачёркнуто)[^\]]*\])*$", re.MULTILINE)
_TARGETS_RE = re.compile(r"^Разбери сегменты: (.*)$", re.MULTILINE)


def default_parse_item(idx: int, text: str) -> dict[str, Any]:
    return {
        "segment": idx, "type": "task", "title": text, "date": None, "start_time": None, "end_date": None,
        "end_time": None, "topic_guess": "", "subject": None, "stage": None, "importance": None,
        "confidence": 0.9,
    }


def telegram_error(kind: str, message: str = "") -> Exception:
    """A real aiogram exception as BotMessenger would raise it: forbidden, bad_request or retry_after."""
    from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
    from aiogram.methods import SendMessage

    method = SendMessage(chat_id=CHAT, text="x")
    if kind == "forbidden":
        return TelegramForbiddenError(method=method, message=message or "Forbidden: bot was kicked")
    if kind == "retry_after":
        return TelegramRetryAfter(method=method, message=message or "Too Many Requests", retry_after=5)
    return TelegramBadRequest(method=method, message=message or "Bad Request: message thread not found")


class ScriptedProvider:
    """The paid provider behind ScriptedLLM: it sees what a real one would (redacted text, aggregates as JSON)."""

    name = "gigachat"
    paid = True

    def __init__(self, owner: ScriptedLLM) -> None:
        self.owner = owner

    async def complete(self, req: LLMRequest) -> dict[str, Any]:
        self.owner.requests.append(req)
        if self.owner.fail is not None:
            raise self.owner.fail
        content = req.content
        if req.task in self.owner.aggregate_tasks:
            content = json.loads(content)
        if req.task in self.owner.responses:
            return self.owner.responses[req.task](content)
        if req.task == "parse":
            return self.owner._parse(content)
        raise LLMError(f"no scripted response for {req.task}")


class ScriptedLLM(LLM):
    """The real LLM facade (redaction, the aggregate guard, the budget, usage) over a scripted provider.

    'parse' is answered from rules: substring -> overrides dict, list of dicts, or None (skip). Other tasks are
    answered by callables in `responses[task]`. `calls` keeps what the code asked, `requests` what the provider
    got; `fail` makes the provider raise; `paid_today` adds calls made "earlier today".
    """

    def __init__(self, db: Database, clock: Clock, rules: dict[str, Any] | None = None, *,
                 paid_daily_limit: int = 300) -> None:
        self.rules: dict[str, Any] = rules or {}
        self.responses: dict[str, Callable[[Any], dict[str, Any]]] = {}
        self.calls: list[tuple[str, str, Any]] = []
        self.requests: list[LLMRequest] = []
        self.aggregate_tasks: set[str] = set()
        self.fail: Exception | None = None
        self.paid_today = 0
        super().__init__(providers={"gigachat": ScriptedProvider(self)}, usage=UsageRepo(db),
                         clock=clock, paid_daily_limit=paid_daily_limit)

    async def complete(self, task, schema, data_class, *, system, content, **kwargs) -> dict[str, Any]:
        self.calls.append((task, data_class, content))
        if data_class == "aggregate":
            self.aggregate_tasks.add(task)
        return await super().complete(task, schema, data_class, system=system, content=content, **kwargs)

    async def paid_calls_today(self) -> int:
        return await super().paid_calls_today() + self.paid_today

    def _parse(self, content: str) -> dict[str, Any]:
        segs = {int(i): t for i, t in _SEG_RE.findall(content)}
        targets = [int(x) for x in _TARGETS_RE.search(content)[1].split(", ")]  # type: ignore[index]
        items, skipped = [], []
        for idx in targets:
            text = segs[idx]
            rule: Any = "default"
            for key, value in self.rules.items():
                if key in text:
                    rule = value
                    break
            if rule is None:
                skipped.append(idx)
                continue
            overrides = [{}] if rule == "default" else (rule if isinstance(rule, list) else [rule])
            for o in overrides:
                items.append({**default_parse_item(idx, text), **o})
        return {"items": items, "skipped": skipped}


async def make_env(db, clock, *, features=None, calendar=True, kv=None, **settings_kw) -> SimpleNamespace:
    """The owner's context on fakes with the PROD settings (rhythm off, the evening check, the board): a test
    of a branch prod does not run asks for it by name, `kv={"rhythm": True}`."""
    settings = Settings(_env_file=None, owner_id=OWNER, planner_chat_id=CHAT, bot_token="x", **settings_kw)
    tg = FakeMessenger()
    llm = ScriptedLLM(db, clock, paid_daily_limit=settings.paid_daily_limit)
    cal = FakeCalendar() if calendar else None
    ctx = await build_context(settings, tg=tg, llm=llm, calendar_port=cal, clock=clock,
                              features=features or [], db=db)
    for thread_id, name in ((10, "summary"), (20, "itmo (study)"), (30, "docs"), (40, "me"), (50, "gym"),
                            (60, "work"), (70, "fam"), (80, "ритм")):
        await ctx.topics.upsert(thread_id, name)
    # Feature tests were written against these defaults; the production defaults differ.
    await ctx.kv.set("ask_mood", False)
    await ctx.kv.set("rhythm", False)  # prod: off
    await ctx.kv.set("morning_time", "08:30")
    await ctx.kv.set("lab_day", None)
    await ctx.kv.set("evening_check", True)  # prod: the check, not the full review
    await ctx.kv.set("plan_source", "board")  # prod: the bot's own plan posts
    for key, value in {**NONPROD, **(kv or {})}.items():  # a branch prod does not run, asked for by name
        if key == "feed":
            continue
        await ctx.kv.set(key, value)
    return SimpleNamespace(ctx=ctx, tg=tg, llm=llm, cal=cal, clock=clock)


# @pytest.mark.nonprod(rhythm=True, evening_check=False, plan_source="pin", feed=False): a test of
# a branch prod does not run, named on the test (tests/conftest.py fills this for the test's duration).
# make_env takes the settings, live_env takes plan_source and feed (False: no «лента» topic).
NONPROD: dict = {}

BOT_THREAD = 90  # the «бот» topic in live_env, a thread id no other topic uses
FEED_THREAD = 85  # «лента» in live_env: prod has the feed bound


async def live_env(db, clock, *, features=None, **settings_kw) -> SimpleNamespace:
    """The prod wiring: a real Bot on a recording session with QuietTopics, BotMessenger as the port, the
    production dispatcher and the LIVE defaults (no make_env overrides): the feed bound, the board."""
    from planner.bot.dispatcher import build_dispatcher, install_session_middlewares
    from planner.tg import BotMessenger
    from tests.tg_session import recording_bot

    settings = Settings(_env_file=None, owner_id=OWNER, planner_chat_id=CHAT, bot_token="x", **settings_kw)
    bot, session = recording_bot()
    llm = ScriptedLLM(db, clock, paid_daily_limit=settings.paid_daily_limit)
    ctx = await build_context(settings, tg=BotMessenger(bot, CHAT), llm=llm, calendar_port=FakeCalendar(),
                              clock=clock, features=features or [], db=db)
    for thread_id, name in ((10, "summary"), (20, "itmo (study)"), (30, "docs"), (40, "me"), (50, "gym"),
                            (60, "work"), (70, "fam"), (80, "ритм"), (BOT_THREAD, "бот"),
                            (FEED_THREAD, "лента")):
        await ctx.topics.upsert(thread_id, name)
    await ctx.kv.set("plan_source", "board")  # prod is on the board; his seed still says pin
    if "plan_source" in NONPROD:  # a branch prod does not run, asked for by name (@pytest.mark.nonprod)
        await ctx.kv.set("plan_source", NONPROD["plan_source"])
    if NONPROD.get("feed") is False:
        await ctx.topics.upsert(FEED_THREAD, "архив")  # the thread stays, the «лента» role goes
    install_session_middlewares(bot, ctx)
    return SimpleNamespace(ctx=ctx, bot=bot, session=session, llm=llm, clock=clock, dp=build_dispatcher(ctx))


def installed(*names: str) -> list[str]:
    """The named features this copy has, in the order given: a copy may leave some of them out."""
    return [f.name for f in load_features(names)]


def prod_guest_features() -> list:
    """The features app.start_access builds a guest with (`packs.guest_features(ctx.features)`) on an instance with
    every pack: a test of a guest through the real dispatcher gives him these, not an empty list."""
    from planner.features import load_features
    from planner.packs import guest_features

    return guest_features(load_features())


def make_msg(
    text: str, msg_id: int = 1, *, thread_id: int | None = 10, topic: str | None = "summary",
    date: datetime | None = None, edited: datetime | None = None, struck=None, reply_to: int | None = None,
    forward_from: str | None = None, kind: str = "text",
) -> IncomingMessage:
    from zoneinfo import ZoneInfo

    return IncomingMessage(
        chat_id=CHAT, msg_id=msg_id, thread_id=thread_id,
        date=date or datetime(2026, 10, 16, 11, 0, tzinfo=ZoneInfo("Europe/Moscow")),
        text=text, kind=kind, edited_date=edited, struck=list(struck or []), forward_from=forward_from,
        topic=topic, reply_to_msg_id=reply_to,
    )


__all__ = ["BOT_THREAD", "CHAT", "FEED_THREAD", "NONPROD", "OWNER", "FakeMessenger", "ScriptedLLM", "Sent", "field",
           "live_env", "make_env", "make_msg", "prod_guest_features"]


TEST_TOKEN = "123456:TESTtoken"


def test_bot(me=None) -> Bot:
    """A Bot that never reaches the network; `me` pre-fills getMe (the bot's own user)."""
    bot = Bot(TEST_TOKEN)
    if me is not None:
        bot._me = me
    return bot


test_bot.__test__ = False  # not a test, whatever module imports it


@asynccontextmanager
async def wired(e, me=None):
    """Wire an env to the real dispatcher: e.dp, e.bot, e.n; the bot session is closed on exit."""
    e.dp = build_dispatcher(e.ctx)
    e.bot = test_bot(me)
    e.n = 0
    try:
        yield e
    finally:
        await e.bot.session.close()


async def feed(env, message, *, edited: bool = False) -> None:
    """Feed one message (or its edit) through env.dp as a numbered update."""
    env.n += 1
    update = Update(update_id=env.n, edited_message=message) if edited else Update(update_id=env.n, message=message)
    await env.dp.feed_update(env.bot, update)


class StudyHost(Feature):
    """The owner's side of the study layer, as his groupmates' chat feature fills it: published at start, read anew
    by snapshot.refresh. For the tests of what another person sees of it."""

    name = "study_host"

    def settings(self) -> list[SettingSpec]:
        from planner.features.study.pairs import GROUP_HIDE

        return [GROUP_HIDE]

    async def on_startup(self, ctx: AppContext) -> None:
        from planner.features.study.snapshot import STUDY_LAYER, StudyLayer, refresh

        if ctx.runs_instance:
            ctx.extras[STUDY_LAYER] = StudyLayer()
            await refresh(ctx)

    async def on_item_event(self, ctx: AppContext, event: Any) -> None:
        from planner.features.study.snapshot import STUDY_LAYER

        if (layer := ctx.extras.get(STUDY_LAYER)) is not None:
            layer.dirty = True


def no_quotes(monkeypatch: Any) -> None:
    """The markets' sources do not answer (a test has no network); nothing to do in a copy without the markets."""
    async def silent(*_: Any, **__: Any) -> dict:
        return {}

    for feature in load_features(("markets",)):
        hub = import_module(f"{type(feature).__module__}.service").MarketsHub
        monkeypatch.setattr(hub, "quotes", silent)


class VirtualTime:
    """time.monotonic and asyncio.sleep without waiting: the clock jumps to the earliest sleeper once nothing else
    has work to do this loop turn. `slept`: what was asked for."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []
        self._wakes: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        wake = self.now + seconds
        self._wakes.append(wake)
        try:
            while True:
                await asyncio.sleep(0)
                if self.now >= wake:
                    return
                if wake <= min(self._wakes):
                    self.now = wake
        finally:
            self._wakes.remove(wake)
