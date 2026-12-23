"""The owner's rules end to end on the prod wiring: real Bot, QuietTopics on the session, BotMessenger, the
production dispatcher and the LIVE defaults. What is asserted is what would reach Telegram."""


import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import (
    EditMessageText,
    SetMessageReaction,
)

from planner.tg import BotMessenger
from tests.fakes import CHAT
from tests.tg_session import recording_bot


# --- BotMessenger: what each port call sends ---------------------------------------------------------------

@pytest.fixture
async def port():
    bot, session = recording_bot()
    yield BotMessenger(bot, CHAT), session
    await bot.session.close()


async def test_bot_messenger_send_and_reply(port):
    tg, session = port
    first = await tg.send("x", thread_id=90)
    second = await tg.send("y", reply_to=first, chat_id=5)
    plain, reply = session.calls
    assert (plain.chat_id, plain.message_thread_id, plain.reply_parameters) == (CHAT, 90, None)
    assert reply.chat_id == 5 and reply.reply_parameters.message_id == first
    assert reply.reply_parameters.allow_sending_without_reply and second != first


@pytest.mark.parametrize(("reason", "raised"), [
    ("Bad Request: message is not modified", None),
    ("Bad Request: message to edit not found", LookupError),
    ("Bad Request: message can't be edited", LookupError),
    ("Bad Request: can't parse entities", TelegramBadRequest),
])
async def test_bot_messenger_edit_errors(port, reason, raised):
    tg, session = port
    session.fail_next("EditMessageText", TelegramBadRequest(method=EditMessageText(text="x"), message=reason))
    if raised is None:
        await tg.edit(5, "x")
    else:
        with pytest.raises(raised):
            await tg.edit(5, "x")


async def test_bot_messenger_quiet_calls(port):
    tg, session = port
    session.fail_next("SetMessageReaction", TelegramBadRequest(method=SetMessageReaction(chat_id=CHAT, message_id=1),
                                                               message="Bad Request: REACTION_INVALID"))
    await tg.react(1, "👌")  # reactions disabled in the chat: ignored
    await tg.react(2, "👌")
    await tg.delete(3)
    await tg.send_clip("voice", "file-1", thread_id=90)
    await tg.send_sticker("st-1", thread_id=90)
    await tg.copy(CHAT, 7, thread_id=60)
    names = [type(m).__name__ for m in session.calls]
    assert names == ["SetMessageReaction", "DeleteMessage", "SendVoice", "SendSticker",
                     "CopyMessage"]
    assert all(m.disable_notification for m in session.named("SendVoice", "SendSticker"))


async def test_bot_messenger_sets_the_menu_of_one_chat(port):
    tg, session = port
    await tg.set_commands([("day", "пары и дедлайны")], chat_id=-1009990001)
    (call,) = session.named("SetMyCommands")
    assert [(c.command, c.description) for c in call.commands] == [("day", "пары и дедлайны")]
    assert call.scope.type == "chat" and call.scope.chat_id == -1009990001


async def test_bot_messenger_without_a_chat_refuses():
    bot, _ = recording_bot()
    with pytest.raises(RuntimeError):
        await BotMessenger(bot, None).send("x")
    await bot.session.close()
