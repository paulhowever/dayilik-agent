"""`dayilik chat`: the bot in a terminal, without Telegram.

A line typed here becomes a Telegram update and goes through the production dispatcher; what the bot would send to
Telegram is printed instead (ConsoleSession). Without a model the answers come from planner/demo/answers.json, the
clock stands still and the plan lives in a temporary folder; with a model (ANTHROPIC_API_KEY, GIGACHAT_AUTH_KEY, or
OPENAI_BASE_URL with OPENAI_MODEL; the environment or .env) it answers and the plan stays in data/chat. --live asks
for a model and stops without one. No reminders: the scheduler is not run.

`dayilik trace`: the way of one message through the planner, printed (planner/trace_cli.py).

`dayilik eval`: the evaluation in evals/, which the repository has and an installed copy may not.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
import tempfile
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from html import unescape
from pathlib import Path
from typing import Any

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.enums import ParseMode
from aiogram.methods import TelegramMethod
from aiogram.types import CallbackQuery, Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update, User

from planner.bot.dispatcher import build_dispatcher, install_session_middlewares
from planner.clock import Clock, FixedClock
from planner.config import Settings
from planner.context import build_context
from planner.db import Database
from planner.lifecycle import shutdown
from planner.llm import LLM
from planner.llm.recorded import RecordedProvider, load
from planner.repo.small import UsageRepo
from planner.storage import owner_layout
from planner.tg import BotMessenger

YOU = 1  # the one person of the terminal: his private chat with the bot has the same id
BOT = User(id=2, is_bot=True, first_name="dayilik", username="planner_bot")
CHAT = Chat(id=YOU, type="private")
NOON = datetime(2026, 10, 12, 10, 0)  # the Monday the recorded answers are dated from
PACKS = "itmo"  # the core and the study features: none of them needs an account
QUIT = ("/quit", "/exit")
_TAG = re.compile(r"<[^>]+>")

Read = Callable[[], Awaitable[str | None]]
Write = Callable[[str], None]


def plain(html: str) -> str:
    return unescape(_TAG.sub("", html))


def buttons(markup: Any) -> list[InlineKeyboardButton]:
    if not isinstance(markup, InlineKeyboardMarkup):
        return []
    return [b for row in markup.inline_keyboard for b in row if b.callback_data]


@dataclass
class Shown:
    """A message of the bot as the terminal has it now."""

    text: str
    buttons: list[InlineKeyboardButton] = field(default_factory=list)


class ConsoleSession(BaseSession):
    """The bot's connection to Telegram that prints instead of sending: nothing leaves the process."""

    def __init__(self, write: Write, clock: Clock) -> None:
        super().__init__()
        self.write, self.clock = write, clock
        self.messages: dict[int, Shown] = {}
        self.last_id = 0

    def next_id(self) -> int:
        self.last_id += 1
        return self.last_id

    def show(self, msg_id: int, html: str, markup: Any, *, mark: str = "") -> None:
        shown = Shown(html, buttons(markup))
        self.messages[msg_id] = shown
        keys = "  ".join(f"[{n}] {b.text}" for n, b in enumerate(shown.buttons, 1))
        self.write(mark + plain(html) + (f"\n{keys}" if keys else ""))

    def pressable(self) -> tuple[int, Shown] | None:
        """The last message that still has buttons."""
        return next(((n, m) for n, m in sorted(self.messages.items(), reverse=True) if m.buttons), None)

    async def make_request(
        self, bot: Bot, method: TelegramMethod[Any], timeout: int | None = None  # noqa: ASYNC109 - aiogram's API
    ) -> Any:
        name = type(method).__name__
        target = getattr(method, "message_id", None)
        html = getattr(method, "text", None) or getattr(method, "caption", None) or ""
        markup = getattr(method, "reply_markup", None)
        if name == "GetMe":
            return BOT
        if name in ("EditMessageText", "EditMessageCaption", "EditMessageReplyMarkup"):
            before = self.messages.get(target or 0, Shown(""))
            if name == "EditMessageReplyMarkup" or html == before.text:  # the buttons only: nothing new to read
                self.messages[target or 0] = Shown(before.text, buttons(markup))
            else:
                self.show(target or 0, html, markup, mark="(правка) ")
        elif name == "DeleteMessage":
            self.messages.pop(target or 0, None)
        elif name == "AnswerCallbackQuery" and html:
            self.write(f"({html})")
        elif method.__returning__ is Message:
            msg_id = self.next_id()
            self.show(msg_id, html or f"({name})", markup)
            return Message(message_id=msg_id, date=self.clock.now(), chat=CHAT, from_user=BOT, text=plain(html))
        return True

    async def stream_content(
        self, url: str, headers: dict[str, Any] | None = None, timeout: int = 30,  # noqa: ASYNC109 - aiogram's API
        chunk_size: int = 65536, raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        yield b""

    async def close(self) -> None:
        return None


def demo_settings(folder: str | Path) -> Settings:
    return Settings(_env_file=None, owner_id=YOU, planner_chat_id=None, bot_token="", packs=PACKS,  # type: ignore[call-arg]
                    data_dir=str(folder))


def live_settings() -> Settings:
    """The model's settings from the environment or .env; not the bot's token, chat or base."""
    return Settings().model_copy(update={"owner_id": YOU, "planner_chat_id": None, "bot_token": "", "packs": PACKS,
                                         "data_dir": "data/chat"})


def has_model(settings: Settings) -> bool:
    return bool(settings.anthropic_api_key or settings.gigachat_auth_key
                or (settings.openai_base_url and settings.openai_model))


def wants_recorded(settings: Settings, *, offline: bool) -> bool:
    return offline or not has_model(settings)


def greeting(settings: Settings, clock: Clock, *, recorded: bool, own: bool = False) -> str:
    """own: every call goes to the person's own server, so none costs money."""
    if not recorded:
        who = (f"Отвечает модель {settings.openai_model} на вашем сервере." if own
               else "Отвечает настоящая модель, вызовы платные.")
        return (f"{who} План — в папке {settings.data_dir}.\n"
                "Кнопка — её номер, отмена — /undo, выход — /quit.")
    said = "\n".join(f"  {s['said']}" for s in load())
    return (f"Демо без модели и сети: ответы придуманы заранее, в том виде, в каком их даёт модель, часы стоят на "
            f"{clock.now():%d.%m.%Y %H:%M} (пн), план исчезнет после выхода.\nОтветы есть на:\n{said}\n"
            "Кнопка — её номер, отмена — /undo, команды — /help, выход — /quit.")


async def chat(settings: Settings, read: Read, write: Write, *, recorded: bool) -> None:
    """The talk: a line from `read` (None: the end), everything the bot says to `write`."""
    clock = FixedClock(NOON, settings.tz) if recorded else Clock(settings.tz)
    session = ConsoleSession(write, clock)
    bot = Bot("1:console", session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    db = Database(owner_layout(settings).db)
    await db.connect()
    llm = LLM(providers={"recorded": RecordedProvider()}, usage=UsageRepo(db), clock=clock,
              paid_daily_limit=settings.paid_daily_limit, paid_order=["recorded"]) if recorded else None
    ctx = await build_context(settings, tg=BotMessenger(bot, YOU), llm=llm, calendar_port=None, clock=clock, db=db)
    install_session_middlewares(bot, ctx)
    dp = build_dispatcher(ctx)
    you = User(id=YOU, is_bot=False, first_name="you")
    # plain http is a local or private address (config.safe_base_url); https may be anyone's paid API
    own = ctx.llm.paid_order == ["openai"] and str(settings.openai_base_url).startswith("http:")
    write(greeting(settings, clock, recorded=recorded, own=own))
    n = 0
    try:
        while (line := await read()) is not None and line.strip() not in QUIT:
            n, text, last = n + 1, line.strip(), session.pressable()
            if not text:
                continue
            if text.isdecimal() and last is not None and 1 <= int(text) <= len(last[1].buttons):
                msg_id, shown = last
                message = Message(message_id=msg_id, date=clock.now(), chat=CHAT, from_user=BOT, text=plain(shown.text))
                update = Update(update_id=n, callback_query=CallbackQuery(
                    id=str(n), from_user=you, chat_instance="console", message=message,
                    data=shown.buttons[int(text) - 1].callback_data))
            else:
                update = Update(update_id=n, message=Message(
                    message_id=session.next_id(), date=clock.now(), chat=CHAT, from_user=you, text=text))
            await dp.feed_update(bot, update)
    finally:
        await shutdown(ctx, close_session=session.close())


async def _typed() -> str | None:
    try:
        line = await asyncio.to_thread(input, "\n> ")
    except EOFError:
        return None
    if not sys.stdin.isatty():  # piped: the transcript shows what was said
        print(line)
    return line


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="dayilik", description="A planner bot in the terminal.")
    commands = parser.add_subparsers(dest="command", required=True)
    talk = commands.add_parser("chat", help="talk to the bot here, without Telegram")
    mode = talk.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="recorded answers even when a model is set")
    mode.add_argument("--live", action="store_true", help="a real model, never the recorded answers")
    from planner import trace_cli  # here: it takes the terminal's session from this module

    show = commands.add_parser("trace", help="the way of one message through the planner, on a demo plan")
    trace_cli.add_options(show)
    test = commands.add_parser("eval", help="what wrong answers of a model do to the plan, with the guards and without")
    command, missing = None, ""
    try:
        from evals import command
        command.add_options(test)
    except ImportError as exc:  # evals/ is not next to the package: `chat` works without it
        missing = str(exc)
    args = parser.parse_args(argv)
    if args.command == "eval":
        if command is None:
            test.error(f"no evals/ here, run it from the repository ({missing})")
        return command.run(test, args)
    if args.command == "trace":
        return trace_cli.run(show, args)
    logging.basicConfig(level=logging.ERROR)
    live = live_settings()
    if args.live and not has_model(live):
        talk.error("no model: set OPENAI_BASE_URL and OPENAI_MODEL, or a model key (.env.example)")
    try:
        if wants_recorded(live, offline=args.offline):
            with tempfile.TemporaryDirectory(prefix="dayilik-") as folder:
                asyncio.run(chat(demo_settings(folder), _typed, print, recorded=True))
        else:
            asyncio.run(chat(live, _typed, print, recorded=False))
    except KeyboardInterrupt:
        print()
