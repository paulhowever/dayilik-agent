"""Entering the Mini App by command: «бот» in the group gets a link to the bot's
private chat (a group has no web_app buttons), the private chat gets a web_app button with the current address, no
address means a line instead of a button. The address itself never goes into a message text."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from aiogram.types import Chat, Message, Update, User

from planner.bot.handlers_core import settings_answer
from tests.fakes import BOT_THREAD, CHAT, OWNER, live_env
from tests.test_access import UID, Welcome, let_in, make_access, say, started, stopped, texts, to

ADDRESS = "https://app.example.test"
BOT_NAME = "planner_test_bot"
ME = User(id=1, is_bot=True, first_name="planner", username=BOT_NAME)
UNAVAILABLE = "приложение сейчас недоступно"
FORUM = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")


def owner_msg(text: str, *, private: bool, n: int = 1) -> Message:
    chat = Chat(id=OWNER, type="private") if private else FORUM
    extra = {} if private else {"message_thread_id": BOT_THREAD, "is_topic_message": True}
    return Message(message_id=n, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=chat,
                   from_user=User(id=OWNER, is_bot=False, first_name="P"), text=text, **extra)


@pytest.fixture
async def live(db, clock):
    e = await live_env(db, clock, webapp_port=8088, webapp_url=ADDRESS)
    e.bot._me = ME
    e.n = 0
    yield e
    await e.bot.session.close()


async def ask(e, text: str, *, private: bool):
    e.n += 1
    await e.dp.feed_update(e.bot, Update(update_id=e.n, message=owner_msg(text, private=private, n=e.n)))
    return e.session.sends()[-1]


def button(sent):
    (b,) = [b for row in sent.reply_markup.inline_keyboard for b in row]
    return b


async def test_in_the_group_the_button_is_a_link_to_the_private_chat(live):
    sent = await ask(live, "/settings", private=False)
    b = button(sent)
    assert b.text == "Открыть daylik"
    assert b.url == f"https://t.me/{BOT_NAME}?start=settings"
    assert b.web_app is None
    assert ADDRESS not in sent.text


async def test_the_text_of_settings_is_the_same_with_and_without_the_button(live):
    sent = await ask(live, "/settings", private=True)
    assert sent.text == await settings_answer(live.ctx, "")


async def test_in_the_private_chat_the_button_opens_the_app(live):
    sent = await ask(live, "/settings", private=True)
    b = button(sent)
    assert b.web_app.url == ADDRESS and b.url is None
    assert ADDRESS not in sent.text


@pytest.mark.parametrize("private", [False, True])
async def test_no_address_means_a_line_and_no_button(db, clock, private):
    e = await live_env(db, clock)  # WEBAPP_PORT=0: the Mini App is off
    e.bot._me = ME
    e.n = 0
    sent = await ask(e, "/settings", private=private)
    assert sent.text == await settings_answer(e.ctx, "") + "\n\n" + f"<i>{UNAVAILABLE}</i>"
    assert sent.reply_markup is None
    await e.bot.session.close()


async def test_setting_a_value_answers_as_before_without_a_button(live):
    sent = await ask(live, "/settings push_limit 4", private=False)
    assert sent.text == "push_limit = 4"
    assert sent.reply_markup is None


async def test_start_settings_gives_the_owner_the_web_app_button(live):
    sent = await ask(live, "/start settings", private=True)
    assert button(sent).web_app.url == ADDRESS
    assert ADDRESS not in sent.text


async def test_a_plain_start_is_still_the_help(live):
    sent = await ask(live, "/start", private=True)
    assert sent.text.startswith("/day")  # the short map, not the settings' entry
    assert [b.text for row in sent.reply_markup.inline_keyboard for b in row] == ["daylik", "Все команды"]


async def test_start_settings_with_no_address_says_so(db, clock):
    e = await live_env(db, clock)
    e.n = 0
    sent = await ask(e, "/start settings", private=True)
    assert UNAVAILABLE in sent.text and sent.reply_markup is None
    await e.bot.session.close()


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path), webapp_port=8088, webapp_url=ADDRESS))
    e.welcome = Welcome()
    await make_access(e, tmp_path, features=[e.welcome])
    e.tmp = tmp_path
    yield e
    await stopped(e)


async def test_an_approved_guest_gets_the_button_and_a_stranger_a_request(env):
    await say(env, UID + 100, "/start settings")  # a stranger: the usual request card for the owner
    (receipt,) = to(env, UID + 100)  # «заявка ушла» carries «Открыть daylik» (the door, not the settings)
    assert [b.web_app.url for row in receipt.reply_markup.inline_keyboard for b in row if b.web_app] == [ADDRESS]
    assert any(m.reply_markup for m in to(env, OWNER))
    await let_in(env)
    await say(env, UID, "/start settings")
    (b,) = [b for row in to(env, UID)[-1].reply_markup.inline_keyboard for b in row]
    assert b.web_app.url == ADDRESS
    assert all(ADDRESS not in t for t in texts(env, UID))
