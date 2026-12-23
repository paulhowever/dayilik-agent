"""The «daylik» button comes the moment a person gets in, not at the next run of `core.webapp_menu`: right
after «Согласен», and when the owner brings back one who agreed before. The job stays as the safety net."""

import logging

import pytest

from planner.services import access as acc
from planner.webapp.menu import MENU, MenuButtons, _menu_job
from tests.fakes import telegram_error
from tests.test_access import UID, UID2, OWNER, env, let_in, press, said, say, to  # noqa: F401 - env is a fixture
from tests.test_webapp_menu import FakeBot

URL = "https://bot.example.org/"


def with_menu(e, *, url: str = URL, fail: set[int] | None = None) -> FakeBot:
    bot = FakeBot(fail=fail)
    e.ctx.extras[MENU] = MenuButtons(bot)
    e.ctx.settings.webapp_port = 8088
    e.ctx.settings.webapp_url = url
    e.ctx.settings.webapp_tunnel = ""
    return bot


def placed(bot: FakeBot) -> list[tuple[int, str]]:
    return [(chat, type(button).__name__) for chat, button in bot.calls]


def commands_for(e, uid) -> list:
    return [m for m in e.session.named("SetMyCommands") if getattr(m.scope, "chat_id", None) == uid]


async def test_consent_places_the_button_and_the_commands_without_the_job(env):  # noqa: F811
    bot = with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    assert [(c, b.text) for c, b in bot.calls] == [(UID, "daylik")]  # the door's, since /start; let in: it stays
    assert commands_for(env, UID) == []  # his commands do nothing before «Согласен»
    bot.calls.clear()
    await press(env, UID, "acc:yes")
    assert placed(bot) == []  # the door's button is already «daylik» at the same address: nothing to set again
    assert env.ctx.extras[MENU].placed[UID] == (URL, "daylik")
    assert len(commands_for(env, UID)) == 1


async def test_without_an_address_consent_goes_through_and_no_button_is_set(env):  # noqa: F811
    bot = with_menu(env, url="")
    assert await let_in(env) is not None
    assert env.access.users[UID].consent_at is not None
    assert bot.calls == []


async def test_a_telegram_error_does_not_break_consent_and_is_logged(env, caplog):  # noqa: F811
    bot = with_menu(env, fail={UID})
    with caplog.at_level(logging.WARNING, logger="planner.webapp.menu"):
        assert await let_in(env) is not None
    assert placed(bot) == [(UID, "MenuButtonWebApp")] * 2  # the door's at /start, then the one at «Согласен»
    assert "menu button not set" in caplog.text
    assert UID not in env.ctx.extras[MENU].placed  # the job tries again


@pytest.mark.parametrize("url", [URL, ""])
async def test_bringing_back_one_who_agreed_places_the_button_at_once(env, url):  # noqa: F811
    await let_in(env)
    await env.access.revoke(UID, wipe=False)
    bot = with_menu(env, url=url)
    assert await env.access.unblock(UID) == "вернул"
    assert placed(bot) == ([(UID, "MenuButtonWebApp")] if url else [])


# --- the door: the button from /start on, gone the moment he is out ---

async def test_start_gives_a_stranger_the_door_button_at_once(env):  # noqa: F811
    bot = with_menu(env)
    await say(env, UID, "/start")
    assert env.access.users[UID].status == "pending"
    assert [(c, type(b).__name__, b.text) for c, b in bot.calls] == [(UID, "MenuButtonWebApp", "daylik")]
    assert commands_for(env, UID) == []


async def test_a_message_without_start_gives_no_button(env):  # noqa: F811
    bot = with_menu(env)
    await say(env, UID, "привет")
    assert bot.calls == []
    assert UID not in env.ctx.extras[MENU].placed


@pytest.mark.parametrize("action", ["no", "ban"])
async def test_rejecting_or_banning_takes_the_button_at_once(env, action):  # noqa: F811
    bot = with_menu(env)
    await say(env, UID, "/start")
    bot.calls.clear()
    await press(env, OWNER, f"acc:{action}:{UID}")
    assert placed(bot) == [(UID, "MenuButtonDefault")]
    assert UID not in env.ctx.extras[MENU].placed


async def test_revoking_one_who_never_agreed_takes_the_button(env):  # noqa: F811
    bot = with_menu(env)
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    bot.calls.clear()
    await env.access.revoke(UID, wipe=False)
    assert placed(bot) == [(UID, "MenuButtonDefault")]


async def test_the_job_gives_the_waiting_the_door_and_takes_it_from_the_rejected(env):  # noqa: F811
    from planner.webapp.menu import _menu_job

    bot = with_menu(env, fail={UID})
    await say(env, UID, "/start")  # Telegram refused: no button yet
    await say(env, UID2, "/start", name="Сосед")
    bot.fail = set()
    bot.calls.clear()
    await _menu_job(env.ctx)
    assert (UID, "daylik") in [(c, b.text) for c, b in bot.calls]
    assert commands_for(env, UID) == []  # the job's «/» menu is for those in
    bot.fail = {UID2}
    await press(env, OWNER, f"acc:no:{UID2}")  # the reset at once fails
    bot.fail = set()
    bot.calls.clear()
    await _menu_job(env.ctx)
    assert placed(bot) == [(UID2, "MenuButtonDefault")]
    bot.calls.clear()
    await _menu_job(env.ctx)
    assert bot.calls == []


async def test_an_unread_access_table_takes_no_button(env):  # noqa: F811
    from planner.webapp.menu import _menu_job

    bot = with_menu(env)
    await say(env, UID, "/start")
    bot.calls.clear()
    env.access.loaded = False
    env.access.users.clear()
    await _menu_job(env.ctx)
    assert all(type(b).__name__ != "MenuButtonDefault" for _, b in bot.calls)


# --- «Открыть daylik» under the live entry message ---

def web_app_urls(message) -> list[str]:
    markup = message.reply_markup
    return [b.web_app.url for row in (markup.inline_keyboard if markup else []) for b in row if b.web_app]


async def test_the_receipt_carries_the_open_button_when_there_is_an_address(env):  # noqa: F811
    with_menu(env)
    await say(env, UID, "/start")
    (receipt,) = [m for m in to(env, UID)]
    assert web_app_urls(receipt) == [URL]
    assert [b.text for row in receipt.reply_markup.inline_keyboard for b in row] == ["Открыть daylik"]
    assert URL not in receipt.text


async def test_the_repeat_while_waiting_carries_it_too(env):  # noqa: F811
    with_menu(env)
    await say(env, UID, "/start")
    env.access.monotonic = lambda: 10**9  # past the throttle
    await say(env, UID, "/start")
    assert [web_app_urls(m) for m in to(env, UID)] == [[URL], [URL]]


async def test_without_an_address_the_receipt_has_no_button_and_the_same_text(env):  # noqa: F811
    with_menu(env, url="")
    await say(env, UID, "/start")
    (receipt,) = to(env, UID)
    assert receipt.reply_markup is None and receipt.text == said(acc.REQUEST_SENT)


async def test_the_job_repoints_the_live_receipt_once_per_message_and_not_again(env):  # noqa: F811
    bot = with_menu(env)
    await say(env, UID, "/start")
    await _menu_job(env.ctx)
    assert bot.edits == []  # the receipt went out with this very address
    env.ctx.settings.webapp_url = "https://new.example.org"
    await _menu_job(env.ctx)
    await _menu_job(env.ctx)
    (chat, msg, markup), = bot.edits
    assert chat == UID and msg == await env.access.repo.request_line(UID)
    assert markup.inline_keyboard[0][0].web_app.url == "https://new.example.org"


@pytest.mark.parametrize("reason", ["Bad Request: message is not modified", "Bad Request: message to edit not found"])
async def test_a_refused_edit_is_skipped_and_the_job_goes_on(env, caplog, reason):  # noqa: F811
    bot = with_menu(env)
    await say(env, UID, "/start")
    bot.edit_error = RuntimeError(reason)
    env.ctx.settings.webapp_url = "https://new.example.org"
    with caplog.at_level(logging.INFO, logger="planner.webapp.menu"):
        await _menu_job(env.ctx)  # no exception
    assert len(bot.edits) == 1 and "new.example.org" not in caplog.text
    bot.edits.clear()
    await _menu_job(env.ctx)
    assert bot.edits == []  # no retry


async def test_a_refused_button_sends_the_receipt_once_more_without_it(env, caplog):  # noqa: F811
    with_menu(env, url="http://not-https.example.org")
    env.session.fail_next("SendMessage", telegram_error("bad_request", "Bad Request: BUTTON_URL_INVALID"))
    with caplog.at_level(logging.INFO):
        await say(env, UID, "/start")
    (receipt,) = to(env, UID)
    assert receipt.text == said(acc.REQUEST_SENT) and receipt.reply_markup is None
    assert await env.access.repo.request_line(UID) is not None  # the line is tracked all the same
    assert "not-https" not in caplog.text
