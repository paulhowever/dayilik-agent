"""The setup lives only in the app. After «Согласен»
in the app — the welcome with «Настроить утро»; its «Готово» — the welcome again, with the summary of what is
written, in place of the first. After «Здесь, в чате» — no setup: the defaults, the name from Telegram, one welcome.
Not one question in the chat; the old wizard's buttons answer with a popup. Through the production dispatcher and the
app's server, a guest's production features."""

from __future__ import annotations

import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from planner.models import Item, ItemStatus, ItemType
from planner.services import access as acc
from planner.services.access import decisions, wizard
from planner.webapp.server import build_app
from tests import test_access as ta
from tests.fakes import OWNER, no_quotes
from tests.test_access_cleanup import deleted, record_ids
from planner.webapp.menu import _menu_job
from tests.test_access_menu import URL, web_app_urls, with_menu
from tests.test_capture import news
from tests.test_webapp_setup import HAS, OFF, ON
from tests.test_webapp_status import START, tma

UID = ta.UID
HELLO = decisions.WELCOME.replace("{time}", "10:00")
BODY = ("Пиши сюда как в «Избранное»: «сдать отчёт до пятницы», «напомни в 18:00 позвонить», фото расписания. "
        "Покажу, что записал; не то понял — жми «Не то».")
CHANGE = "Поменять — кнопка daylik внизу или словами: «утро в 8»."
CHANGE_WORDS = "Поменять — словами: «утро в 8»."


@pytest.fixture
async def app(db, clock, tmp_path, monkeypatch):
    no_quotes(monkeypatch)
    e = await ta.started(await ta.live_env(db, clock, data_dir=str(tmp_path)))
    await ta.make_access(e, tmp_path)
    e.client = TestClient(TestServer(build_app(e.ctx, now=lambda: START)))
    await e.client.start_server()
    try:
        yield e
    finally:
        await e.client.close()
        await ta.stopped(e)


async def post(e, path: str, body: object, uid: int = UID) -> tuple[int, dict]:
    resp = await e.client.post(path, data=json.dumps(body), headers={**tma(uid), "Content-Type": "application/json"})
    return resp.status, await resp.json()


async def get(e, path: str, uid: int = UID) -> tuple[int, dict]:
    resp = await e.client.get(path, headers=tma(uid))
    return resp.status, await resp.json()


async def agree_in_app(e, uid: int = UID):
    """/start, the owner's «Пустить», «Согласен» in the app: his context."""
    await ta.say(e, uid, "/start")
    await ta.press(e, OWNER, f"acc:ok:{uid}")
    assert (await post(e, "/api/consent", {"yes": True}, uid))[0] == 200
    return e.ctx.tenants.get(uid)


async def agree_in_chat(e, uid: int = UID):
    """/start, «Пустить», «Здесь, в чате» under «пустили», «Согласен» under the terms: his context."""
    await ta.say(e, uid, "/start")
    await ta.press(e, OWNER, f"acc:ok:{uid}")
    await ta.press_under(e, uid, ta.to(e, uid)[-1], acc.HERE)
    await ta.press(e, uid, "acc:yes")
    return e.ctx.tenants.get(uid)


async def restarted(e, uid: int = UID):
    """A deploy: his context opens again, the resume steps run."""
    await e.ctx.tenants.remove(uid)
    ctx = await e.access._start_or_report(uid)
    await e.access._resume(ctx)
    return ctx


def words(m) -> str:
    return getattr(m, "text", None) or getattr(m, "caption", None) or ""


def labels(m) -> list[str]:
    return [b.text for row in m.reply_markup.inline_keyboard for b in row] if m.reply_markup else []


def asked(e, uid: int = UID) -> list[str]:
    """Anything in his chat that looks like the old questions: «1 из 4», a «wiz:» button."""
    return [words(m) for m in ta.to(e, uid)
            if " из " in words(m).split("\n")[0] or any((b or "").startswith("wiz:") for b in ta.buttons(m))]


def owner_lines(e) -> list[str]:
    return [words(m) for m in e.session.sends() if "согласился" in words(m)]


async def test_consent_and_done_in_the_app_leave_two_messages_the_second_in_place_of_the_first(app):
    with_menu(app)
    ids = record_ids(app)
    await ta.say(app, UID, "/start")
    await ta.press(app, OWNER, f"acc:ok:{UID}")
    n = len(ta.to(app, UID))
    assert (await post(app, "/api/consent", {"yes": True}))[0] == 200
    (hello,) = ta.to(app, UID)[n:]  # the «пустили» became the record of the consent: an edit, not a message
    assert words(hello) == ta.said(HELLO) and labels(hello) == ["Настроить утро"] and web_app_urls(hello) == [URL]
    assert owner_lines(app) == ["✅ <b>Гость</b> @mate согласился и начал в приложении"]
    t = app.ctx.tenants.get(UID)
    assert await wizard.step(t) == wizard.BEGIN and (await get(app, "/api/me"))[1]["wizard"] is True

    assert await post(app, "/api/setup", {"time": "08:00", "name": "Аня", "markets": ON}) == (200, {"done": True})
    first, done = ta.to(app, UID)[n:]
    assert first is hello and done.reply_markup is None and deleted(app)[-1:] == [ids[id(hello)]]
    assert words(done) == ("Готово, это твой планер.\nНастроил: имя Аня · утро в 08:00"
                           + " · курс доллара и крипты" * HAS + ".\n\n"
                           f"{BODY}\n\nКаждое утро в 08:00 пришлю план дня.\n{CHANGE}")
    assert asked(app) == [] and await t.kv.get("occupation") is None
    assert (await get(app, "/api/me"))[1]["wizard"] is False and (await get(app, "/api/wizard"))[0] == 409


async def test_here_in_the_chat_asks_nothing_morning_at_ten_his_telegram_name_one_welcome(app):
    await ta.say(app, UID, "/start")
    await ta.press(app, OWNER, f"acc:ok:{UID}")
    await ta.press_under(app, UID, ta.to(app, UID)[-1], acc.HERE)
    n = len(ta.to(app, UID))
    await ta.press(app, UID, "acc:yes")
    (hello,) = ta.to(app, UID)[n:]
    t = app.ctx.tenants.get(UID)
    assert words(hello) == ("Готово, это твой планер.\nНастроил: имя Гость · утро в 10:00.\n\n"
                            f"{BODY}\n\nКаждое утро в 10:00 пришлю план дня.\n{CHANGE_WORDS}")  # no address here
    assert hello.reply_markup is None and asked(app) == []
    assert await t.kv.get("morning_time") == "10:00" and await t.kv.get("call_name") == "Гость"
    assert await wizard.step(t) == wizard.DONE and await t.kv.get("occupation") is None
    assert owner_lines(app) == ["✅ <b>Гость</b> @mate согласился и начал в чате"]
    assert (await get(app, "/api/setup"))[0] == 409 and (await get(app, "/api/me"))[1]["wizard"] is False
    await ta.say(app, UID, "/start")  # his /start later is the short one, nothing about a setup
    assert ta.texts(app, UID)[-1] == acc.START and len(ta.to(app, UID)) == n + 2


async def test_with_an_address_the_chat_s_welcome_names_the_app_and_has_no_button(app):
    with_menu(app)
    await agree_in_chat(app)
    hello = ta.to(app, UID)[-1]
    assert words(hello).endswith(f"\n{CHANGE}") and hello.reply_markup is None


async def test_closed_without_done_the_welcome_and_its_button_stay_and_open_your_morning(app):
    with_menu(app)
    await agree_in_app(app)
    n, gone = len(ta.to(app, UID)), deleted(app)
    hello = ta.to(app, UID)[-1]
    await restarted(app)
    assert len(ta.to(app, UID)) == n and deleted(app) == gone  # it stays, not sent again
    assert web_app_urls(hello) == [URL]  # the button is the app itself: its first screen is «Твоё утро»
    assert (await get(app, "/api/me"))[1]["wizard"] is True and (await get(app, "/api/setup"))[0] == 200
    await ta.say(app, UID, "/start")  # his /start meanwhile: the short one, the welcome above stays
    assert len(ta.to(app, UID)) == n + 1 and deleted(app) == gone and asked(app) == []


async def test_a_deed_before_done_gets_its_receipt_and_the_welcome_stays(app):
    t = await agree_in_app(app)
    n = len(ta.to(app, UID))
    t.llm.responses["assistant"] = news(topic="summary", lines="сдать лабу до 20.10")
    await ta.say(app, UID, "надо сдать лабу до 20.10")
    assert any("📌" in x for x in ta.texts(app, UID)[n:]) and asked(app) == []
    assert await wizard.step(t) == wizard.BEGIN and (await get(app, "/api/setup"))[0] == 200


async def deed(t, clock) -> None:
    await t.items.insert(Item(type=ItemType.TASK, title="сдать отчёт", topic="summary", all_day=True,
                              status=ItemStatus.ACTIVE, start_at=clock.now()))


def mornings(e) -> list[str]:
    return [x for x in ta.texts(e, UID) if x.startswith("☀️")]


async def run_morning_job(t) -> None:
    job = next(j for f in t.features for j in f.jobs() if j.id == "proactive.morning")
    await job.func(t)


async def test_done_with_a_deed_brings_his_first_morning_once(app, clock):
    t = await agree_in_app(app)
    await deed(t, clock)
    assert (await post(app, "/api/setup", {"time": "10:00", "name": "", "markets": OFF}))[0] == 200
    assert len(mornings(app)) == 1
    assert (await post(app, "/api/setup", {"time": "09:00", "name": "", "markets": OFF}))[0] == 409
    t = await restarted(app)
    await run_morning_job(t)  # and the scheduled one the same day
    assert len(mornings(app)) == 1


async def test_the_scheduled_morning_before_done_is_his_first_and_done_sends_no_second(app, clock):
    t = await agree_in_app(app)
    await deed(t, clock)
    await run_morning_job(t)
    assert len(mornings(app)) == 1
    assert (await post(app, "/api/setup", {"time": "08:00", "name": "", "markets": OFF}))[0] == 200
    assert len(mornings(app)) == 1


@pytest.mark.parametrize("step", ["markets", "morning", "name", wizard.BEGIN])
async def test_a_guest_in_the_old_wizard_on_deploy_day_gets_the_welcome_with_the_app_once(app, step):
    """Guests mid-wizard: the answers they gave are settings; after the restart — one welcome with «Настроить
    утро» in place of the wizard's message; the app opens «Твоё утро» with those values; old buttons are a popup."""
    with_menu(app)
    t = await agree_in_app(app)
    await t.kv.set(wizard.WIZARD, step)  # as a base of the old wizard: on a question, its message on his screen
    await t.kv.set(wizard.ASKED, step)
    await t.kv.set("call_name", "Лис")
    n = len(ta.to(app, UID))
    await restarted(app)
    t = await restarted(app)  # two restarts: one welcome
    (hello,) = ta.to(app, UID)[n:]
    assert words(hello) == ta.said(HELLO) and labels(hello) == ["Настроить утро"]
    assert await wizard.step(t) == wizard.BEGIN and (await get(app, "/api/setup"))[1]["name"] == "Лис"
    app.session.calls.clear()
    await ta.press(app, UID, "wiz:markets:yes")
    await ta.press(app, UID, "wiz:begin:go")
    answers = [c.text for c in app.session.named("AnswerCallbackQuery")]
    assert answers == ["Настройка теперь в daylik"] * 2 and not await t.kv.get("markets_on")
    assert asked(app) == [] and await wizard.step(t) == wizard.BEGIN
    assert (await post(app, "/api/wizard", {"key": "markets", "choice": "yes"}))[0] == 409


async def test_a_guest_who_finished_gets_nothing_new_after_a_restart(app):
    await agree_in_chat(app)
    n = len(ta.to(app, UID))
    t = await restarted(app)
    assert len(ta.to(app, UID)) == n and await wizard.step(t) == wizard.DONE


async def test_the_owner_s_start_and_help_are_as_before(app):
    """The owner's flow is unchanged: no welcome, no setup, his /start is the short map as /help."""
    for command in ("/start", "/help"):
        await ta.say(app, OWNER, command)
    assert ta.texts(app, OWNER)[0] == ta.texts(app, OWNER)[1]
    assert "/whoami" in await ta.full_help(app, OWNER) and not await app.ctx.kv.has(wizard.WIZARD)
    assert (await get(app, "/api/setup", OWNER))[0] == 409 and (await get(app, "/api/me", OWNER))[1]["wizard"] is False


async def test_the_menu_job_repoints_the_setup_button_when_the_address_changes_and_lets_go_at_done(app):
    """The welcome with «Настроить утро» is a live message of the way in: a new tunnel address moves its button,
    one call; after «Готово» the welcome with the summary has no button and the job leaves it alone."""
    bot = with_menu(app)
    await agree_in_app(app)
    await _menu_job(app.ctx)
    assert bot.edits == []  # sent with this very address
    app.ctx.settings.webapp_url = "https://new.example.org"
    await _menu_job(app.ctx)
    await _menu_job(app.ctx)
    ((chat, msg, markup),) = bot.edits
    assert chat == UID and msg == (await app.ctx.tenants.get(UID).kv.get("state:entry_msgs"))["welcome"]
    assert [(b.text, b.web_app.url) for row in markup.inline_keyboard for b in row] == [
        ("Настроить утро", "https://new.example.org")]
    assert (await post(app, "/api/setup", {"time": "10:00", "name": "", "markets": OFF}))[0] == 200
    app.ctx.settings.webapp_url = "https://third.example.org"
    await _menu_job(app.ctx)
    assert len(bot.edits) == 1
