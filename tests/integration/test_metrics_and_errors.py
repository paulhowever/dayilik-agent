"""Usage metrics written by the middleware and the flows (commands, «Не то»), shown in /status;
a handler that fails is one line to the owner an hour, and the bot goes on answering."""

from datetime import timedelta

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from planner.bot.errors import error_text
from planner.features.base import Feature
from tests.integration.harness import BOT_THREAD, CHAT, ITMO, news


async def test_commands_and_not_this_are_counted_and_status_shows_them(make_live):
    live = await make_live()
    live.gpt.on("assistant", news("купить хлеб"))
    await live.say("купить хлеб")
    receipt = live.last_send()
    await live.press(next(b for b in receipt.reply_markup.inline_keyboard[0]).callback_data,
                     under=live.api.msg_id(receipt))
    await live.say("/undo")
    await live.say("/settings", thread=ITMO)  # typed in itmo: still his usage

    events = await live.usage()
    assert ("command", "undo") in events and ("command", "settings") in events
    assert ("button", "cap") in events and ("capture", "wrong") in events
    assert ("capture", "recorded") in events

    mark = live.api.mark()
    await live.say("/status")
    (status,) = live.api.texts(since=mark)
    assert "Использование за 7 дней:" in status and "capture:wrong 1" in status
    assert "Исправления:" in status
    assert ("command", "status") in await live.usage()
    # never a text or an id: only short words
    assert all("хлеб" not in key and not any(ch.isdigit() for ch in key) for _, key in await live.usage())


class Broken(Feature):
    name = "broken"

    def router(self) -> Router:
        router = Router(name="broken")

        @router.message(Command("boom"))
        async def boom(message: Message) -> None:
            raise RuntimeError("купить хлеб: his text must not reach the line")

        return router


def warnings(live, since=0):
    return [(m.chat_id, m.message_thread_id, m.text) for m in live.api.sends(since=since)
            if (m.text or "").startswith("⚠️")]


async def test_a_failing_handler_is_one_line_an_hour_and_the_bot_goes_on(make_live):
    live = await make_live(features=[Broken()])
    for _ in range(3):
        await live.say("/boom")
    assert warnings(live) == [(CHAT, BOT_THREAD, error_text("RuntimeError"))]
    assert ("error", "runtimeerror_command") in await live.usage()

    # the next update is served as usual
    live.gpt.on("assistant", news("купить хлеб"))
    mark = live.api.mark()
    await live.say("купить хлеб")
    assert live.api.texts(since=mark)[-1].startswith("📌 купить хлеб")
    mark = live.api.mark()
    await live.say("/settings")
    assert live.api.sends(since=mark) and warnings(live, mark) == []

    live.clock.set(live.clock.now() + timedelta(hours=1))
    await live.say("/boom")
    assert len(warnings(live)) == 2
