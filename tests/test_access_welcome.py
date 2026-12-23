"""The animation above the welcome after «Согласен»: one message with the welcome as its caption and,
after consent in the app, «Настроить утро» under it; no file or Telegram refuses — the picture; that fails too —
the plain text. The caption is the same in all three."""

import asyncio

import pytest
from aiogram.exceptions import TelegramEntityTooLarge, TelegramNetworkError
from aiogram.methods import SendMessage

from planner.services.access import decisions, wizard
from tests.fakes import CHAT, OWNER, live_env, telegram_error
from tests.test_access import (  # noqa: F401 - env: a fixture
    UID, env, let_in, make_access, press, say, started, stopped, texts, to)
from tests.test_access_menu import URL, web_app_urls, with_menu

MEDIA = ("SendAnimation", "SendPhoto")


@pytest.fixture(autouse=True)
def covers(tmp_path_factory, monkeypatch):
    """The welcome's two files: any bytes do, Telegram is not here to look at them."""
    folder = tmp_path_factory.mktemp("assets")
    for _, name in decisions.COVERS:
        (folder / name).write_bytes(name.encode())
    monkeypatch.setattr(decisions, "ASSETS", folder)


HELLO = decisions.WELCOME.replace("{time}", "10:00")


def welcomes(e, uid=UID):
    """Every message that went to him with the welcome's words: (how it went, the message)."""
    return [(type(m).__name__, m) for m in to(e, uid)
            if (getattr(m, "text", None) or getattr(m, "caption", None)) == HELLO]


def labels(m) -> list[str]:
    return [b.text for row in m.reply_markup.inline_keyboard for b in row] if m.reply_markup else []


def refused():
    return telegram_error("bad_request", "Bad Request: wrong file")


def network(kind):
    return kind(method=SendMessage(chat_id=CHAT, text="x"), message="timeout")


async def approved(e, uid=UID):
    """Let in, «Согласен» not pressed yet: the next sends to him are the consent's edit and the welcome."""
    await say(e, uid, "/start")
    await press(e, OWNER, f"acc:ok:{uid}")


async def restarted(e, uid=UID):
    """His context closed and opened again, as a deploy does: the resume steps run."""
    await e.ctx.tenants.remove(uid)
    ctx = await e.access._start_or_report(uid)
    await e.access._resume(ctx)
    return ctx


async def test_the_welcome_is_the_animation_with_the_words_and_the_setup_button(env):  # noqa: F811
    with_menu(env)
    await let_in(env, app=True)
    ((how, m),) = welcomes(env)
    assert how == "SendAnimation" and labels(m) == ["Настроить утро"] and web_app_urls(m) == [URL]
    assert m.animation.data == (decisions.ASSETS / "welcome.mp4").read_bytes()
    assert m.animation.filename == "welcome.mp4" and len(m.caption) <= 1024
    assert env.session.named(*MEDIA) == [m]  # nothing of the kind to the owner


@pytest.mark.parametrize("why", ["no file", "refused", "too large"])
async def test_without_the_animation_the_picture_carries_the_same_words(env, monkeypatch, tmp_path, why):  # noqa: F811
    with_menu(env)
    if why == "no file":
        folder = tmp_path / "assets"
        folder.mkdir()
        (folder / "welcome.jpg").write_bytes((decisions.ASSETS / "welcome.jpg").read_bytes())
        monkeypatch.setattr(decisions, "ASSETS", folder)
    else:
        env.session.fail_next("SendAnimation", refused() if why == "refused" else network(TelegramEntityTooLarge))
    await let_in(env, app=True)
    ((how, m),) = welcomes(env)
    assert how == "SendPhoto" and labels(m) == ["Настроить утро"] and m.photo.filename == "welcome.jpg"
    assert m.photo.data == (decisions.ASSETS / "welcome.jpg").read_bytes()


@pytest.mark.parametrize("why", ["no files", "refused"])
async def test_without_the_picture_too_the_welcome_is_plain_text(env, monkeypatch, tmp_path, why):  # noqa: F811
    with_menu(env)
    if why == "no files":
        monkeypatch.setattr(decisions, "ASSETS", tmp_path / "nowhere")
    else:
        for method in MEDIA:
            env.session.fail_next(method, refused())
    await let_in(env, app=True)
    ((how, m),) = welcomes(env)
    assert how == "SendMessage" and labels(m) == ["Настроить утро"]


async def test_without_an_address_the_welcome_has_no_button(env):  # noqa: F811
    await let_in(env, app=True)
    ((how, m),) = welcomes(env)
    assert how == "SendAnimation" and m.reply_markup is None


async def test_a_double_consent_sends_one_welcome(env):  # noqa: F811
    await approved(env)
    await asyncio.gather(env.access.outsider_button(UID, "acc:yes", None),
                         env.access.outsider_button(UID, "acc:yes", None))
    assert [how for how, _ in welcomes(env)] == ["SendAnimation"]


async def test_a_dead_network_brings_no_second_copy_and_his_start_brings_the_lost_welcome(env):  # noqa: F811
    """The animation may have reached him before the connection died: no picture or text on top of it."""
    env.session.fail_next("SendAnimation", network(TelegramNetworkError))
    t = await let_in(env, app=True)
    assert welcomes(env) == [] and await t.kv.get(wizard.ASKED) is None
    await say(env, UID, "/start")
    assert [how for how, _ in welcomes(env)] == ["SendAnimation"]


async def test_all_three_refused_leaves_the_welcome_to_be_brought_again(env):  # noqa: F811
    await approved(env)
    for method in (*MEDIA, "SendMessage"):
        env.session.fail_next(method, refused())
    # the first SendMessage after «Согласен» is the owner's «согласился и начал»: it takes that failure
    env.session.fail_next("SendMessage", refused())
    await env.access.outsider_button(UID, "acc:yes", None)
    t = env.ctx.tenants.get(UID)
    assert welcomes(env) == [] and await t.kv.get(wizard.ASKED) is None
    await say(env, UID, "/start")
    assert [how for how, _ in welcomes(env)] == ["SendAnimation"]


async def test_a_refused_button_still_brings_the_welcome_without_it(env):  # noqa: F811
    """Telegram may refuse a web_app button (a non-https address): the words go without it."""
    with_menu(env)
    await approved(env)
    for method in (*MEDIA, "SendMessage"):
        env.session.fail_next(method, refused())
    env.session.fail_next("SendMessage", refused())  # the owner's line takes this one
    await env.access.outsider_button(UID, "acc:yes", None)
    ((how, m),) = welcomes(env)
    assert how == "SendAnimation" and m.reply_markup is None


async def test_a_welcome_lost_before_a_night_restart_waits_out_his_quiet_hours_as_text(env, clock):  # noqa: F811
    """The outbox holds text only: after a restart in his quiet hours the welcome waits there and comes as text."""
    with_menu(env)
    t = await let_in(env, app=True)
    await t.kv.set(wizard.ASKED, None)  # the process died before the welcome went out
    clock.set(clock.now().replace(hour=4, minute=45))
    n = len(to(env, UID))
    await restarted(env)
    t = await restarted(env)
    assert len(to(env, UID)) == n
    clock.set(clock.now().replace(hour=8, minute=1))
    await t.notifier.flush_outbox()
    assert texts(env, UID)[n:] == [HELLO] and labels(to(env, UID)[-1]) == ["Настроить утро"]
    assert type(to(env, UID)[-1]).__name__ == "SendMessage"


async def test_consent_in_the_chat_is_one_welcome_with_the_animation_and_no_button(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path)))
    await make_access(e, tmp_path, features=[])
    try:
        with_menu(e)
        await let_in(e)
        (m,) = [m for m in to(e, UID) if (getattr(m, "caption", None) or "").startswith("Готово")]
        assert type(m).__name__ == "SendAnimation" and m.reply_markup is None
        assert texts(e, UID)[-1] == m.caption
    finally:
        await stopped(e)
