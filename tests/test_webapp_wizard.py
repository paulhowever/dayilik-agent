"""The questions after «Согласен» in the Mini App: GET/POST /api/wizard
over the chat's own state machine (services/access/wizard). An answer in the app moves the chat's message, one in the
chat moves the app; «Назад» asks the question before again; /undo takes an answer back wherever it was given. Only a
person who agreed and has questions left gets it. Through the production dispatcher, a guest's production features."""

from __future__ import annotations

import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from planner.services.access import wizard
from planner.webapp.server import build_app
from tests import test_access as ta
from tests.fakes import CHAT, OWNER
from tests.test_access_wizard import (  # noqa: F401 - two_questions: the two questions these tests use
    BEGIN, INVITE, MARKETS, MORNING, WORDS, edits, questions, two_questions)
from tests.test_webapp_status import UID3, START, STRANGER, tma

# The chat wizard is reached no more (the setup is «Твоё утро» in the app, tests/test_setup_in_app.py): these tests
# are skipped until the machine is removed
pytestmark = pytest.mark.skip(reason="the chat wizard is reached no more; its removal is the next step")

UID, UID2 = ta.UID, ta.UID2
FIRST = {"key": "markets", "n": 1, "of": 2, "text": "Курсы и крипта в утре?",
         "options": [["Да: $, BTC, ETH", "yes"], ["Нет", "no"]]}
SECOND = {"key": "morning", "n": 2, "of": 2, "text": "Во сколько присылать план дня?",
          "options": [["08:00", "08"], ["09:00", "09"], ["10:00", "10"]]}
DONE = "Настроил: курсы в утре · утро в 08:00."
NOTHING = {"done": True, "summary": "Оставил всё как было."}


@pytest.fixture
async def app(db, clock, tmp_path):
    e = await ta.started(await ta.live_env(db, clock, data_dir=str(tmp_path)))
    await ta.make_access(e, tmp_path)
    e.client = TestClient(TestServer(build_app(e.ctx, now=lambda: START)))
    await e.client.start_server()
    try:
        yield e
    finally:
        await e.client.close()
        await ta.stopped(e)


async def shown(e, uid: int = UID) -> tuple[int, dict]:
    resp = await e.client.get("/api/wizard", headers=tma(uid))
    return resp.status, await resp.json()


async def tap(e, body: object, uid: int = UID) -> tuple[int, dict]:
    resp = await e.client.post("/api/wizard", data=json.dumps(body),
                               headers={**tma(uid), "Content-Type": "application/json"})
    return resp.status, await resp.json()


async def me(e, uid: int = UID) -> dict:
    return await (await e.client.get("/api/me", headers=tma(uid))).json()


async def test_the_app_asks_one_by_one_and_the_chats_message_ends_as_the_summary(app):
    t = await ta.let_in(app)
    assert (await me(app))["wizard"] is True
    assert await shown(app) == (200, FIRST)  # «Начать» is the chat's: the app opens on the first question
    assert await t.kv.get(wizard.WIZARD) == wizard.BEGIN and questions(app) == []  # a look moves nothing

    assert await tap(app, {"key": "markets", "choice": "yes"}) == (200, SECOND)
    assert await t.kv.get("markets_on") is True
    (first,) = questions(app)  # the chat's one message, at his step
    assert first.text == "Курсы в утре: да\n\n2 из 2. Во сколько присылать план дня?"

    status, body = await tap(app, {"key": "morning", "choice": "08"})
    assert (status, body) == (200, {"done": True, "summary": "Настроил: курсы в утре · утро в 08:00."})
    assert edits(app)[-1].text == f"Настроил: курсы в утре · утро в 08:00.\n{WORDS}\n\n{INVITE}"
    assert await t.kv.get("morning_time") == "08:00" and len(questions(app)) == 1
    assert (await me(app))["wizard"] is False
    assert (await shown(app))[0] == 409 and (await tap(app, {"key": "morning", "choice": "09"}))[0] == 409
    assert await t.kv.get("morning_time") == "08:00"


async def test_skip_is_always_there_and_leaves_everything_as_it_was(app):
    t = await ta.let_in(app)
    assert await tap(app, {"key": "markets", "choice": "skip"}) == (200, SECOND)
    assert await tap(app, {"key": "morning", "choice": "skip"}) == (200, NOTHING)
    assert not await t.kv.get("markets_on") and await t.kv.get("morning_time") == "10:00"


async def test_left_in_the_app_the_chat_goes_on_and_an_answer_in_the_chat_moves_the_app(app):
    t = await ta.let_in(app)
    await tap(app, {"key": "markets", "choice": "no"})
    (chat,) = questions(app)
    assert ta.buttons(chat)[0] == MORNING + "08"  # left on step 2 in the app: the chat is on step 2
    await ta.press(app, UID, MORNING + "09")
    assert await t.kv.get("morning_time") == "09:00" and (await shown(app))[0] == 409

    two = await ta.let_in(app, UID2)
    await ta.press(app, UID2, BEGIN)
    await ta.press(app, UID2, MARKETS + "yes")  # answered in the chat: the app opens on the next step
    assert await shown(app, UID2) == (200, SECOND)
    assert await two.kv.get(wizard.WIZARD) == "morning"


async def test_back_asks_the_question_before_again_and_its_new_answer_replaces_the_old(app):
    t = await ta.let_in(app)
    assert (await tap(app, {"back": True}))[0] == 409  # the first question has none before it
    await tap(app, {"key": "markets", "choice": "yes"})
    assert await tap(app, {"back": True}) == (200, FIRST)
    assert edits(app)[-1].text == "1 из 2. Курсы и крипта в утре?"  # the chat follows; its answer is not above it
    assert await tap(app, {"key": "markets", "choice": "no"}) == (200, SECOND)
    assert not await t.kv.get("markets_on")  # «Нет» after a «Да» takes it back
    assert edits(app)[-1].text == "Курсы в утре: нет\n\n2 из 2. Во сколько присылать план дня?"
    await tap(app, {"back": True})
    await tap(app, {"key": "markets", "choice": "skip"})  # a skip after «Назад»: the answer before holds
    assert edits(app)[-1].text == "Курсы в утре: нет\n\n2 из 2. Во сколько присылать план дня?"
    assert (await tap(app, {"key": "morning", "choice": "skip"}))[1] == NOTHING


async def test_undo_takes_back_an_answer_given_in_the_app_as_one_given_in_the_chat(app):
    t = await ta.let_in(app)
    await tap(app, {"key": "markets", "choice": "yes"})
    await ta.say(app, UID, "/undo")
    assert not await t.kv.get("markets_on")
    assert (await tap(app, {"key": "morning", "choice": "skip"}))[1] == NOTHING
    assert edits(app)[-1].text == f"Оставил всё как было.\n{WORDS}\n\n{INVITE}"


async def test_a_step_that_is_not_his_a_forged_choice_and_a_bad_body_change_nothing(app):
    t = await ta.let_in(app)
    for body in ({"key": "morning", "choice": "08"}, {"key": "markets", "choice": "maybe"},
                 {"key": "begin", "choice": "go"}, {"key": "nope", "choice": "yes"}):
        assert (await tap(app, body))[0] == 409, body
    for body in ({}, {"key": "markets"}, {"key": 1, "choice": "yes"}, {"back": "yes"}, [1],
                 {"back": True, "key": "x"}):
        assert (await tap(app, body))[0] == 400, body
    assert await t.kv.get(wizard.WIZARD) == wizard.BEGIN and await t.kv.get("morning_time") == "10:00"
    assert await shown(app) == (200, FIRST) and questions(app) == []


async def test_only_one_who_agreed_and_has_questions_left(app):
    await ta.let_in(app)
    await ta.say(app, UID3, "/start", name="Третий", username="third")
    await ta.press(app, OWNER, f"acc:ok:{UID3}")  # let in, has not agreed
    for uid in (UID3, STRANGER):
        assert (await shown(app, uid))[0] == 403
        assert (await tap(app, {"key": "markets", "choice": "yes"}, uid))[0] == 403
    assert (await shown(app, OWNER))[0] == 409 and (await me(app, OWNER))["wizard"] is False  # the owner has none
    await app.ctx.kv.set("markets_on", False)
    assert (await tap(app, {"key": "markets", "choice": "yes"}, OWNER))[0] == 409
    assert not await app.ctx.kv.get("markets_on")
    old = await ta.let_in(app, UID2)
    await old.kv.set(wizard.WIZARD, None)  # agreed before the wizard existed
    assert (await shown(app, UID2))[0] == 409 and (await me(app, UID2))["wizard"] is False


async def test_two_guests_never_mix_and_nothing_goes_to_the_groupmates_chat(app):
    one, two = await ta.let_in(app, UID), await ta.let_in(app, UID2)
    sent = len(app.session.sends())
    assert await tap(app, {"key": "markets", "choice": "yes"}, UID) == (200, SECOND)
    assert await shown(app, UID2) == (200, FIRST)
    assert await two.kv.get(wizard.WIZARD) == wizard.BEGIN and not await two.kv.get("markets_on")
    assert questions(app, UID2) == [] and edits(app, UID2) == []
    assert (await tap(app, {"key": "morning", "choice": "10"}, UID2))[0] == 409  # his own step, not the other's
    await tap(app, {"key": "markets", "choice": "no"}, UID2)
    await tap(app, {"key": "morning", "choice": "09"}, UID2)
    assert await one.kv.get(wizard.WIZARD) == "morning" and await one.kv.get("morning_time") == "10:00"
    assert await two.kv.get("morning_time") == "09:00"
    # each one's chat only: the owner's chat and the groupmates' hear nothing of it
    assert {m.chat_id for m in app.session.sends()[sent:]} == {UID, UID2} and not ta.to(app, CHAT)[sent:]


async def test_undo_after_back_brings_the_answer_before_into_the_summary(app):
    """«Да», «Назад», «Нет», /undo — the rates are on again (the «Нет» is what was taken back), and
    the summary says so; the same for a time chosen twice."""
    t = await ta.let_in(app)
    await tap(app, {"key": "markets", "choice": "yes"})
    await tap(app, {"back": True})
    await tap(app, {"key": "markets", "choice": "no"})
    await ta.say(app, UID, "/undo")
    assert await t.kv.get("markets_on") is True
    assert await tap(app, {"key": "morning", "choice": "08"}) == (200, {"done": True, "summary": DONE})
    assert edits(app)[-1].text.startswith(DONE + "\n")


async def test_a_plain_no_and_the_same_answer_twice_leave_one_line(app):
    t = await ta.let_in(app)
    await tap(app, {"key": "markets", "choice": "no"})
    await tap(app, {"back": True})
    await tap(app, {"key": "markets", "choice": "no"})
    assert edits(app)[-1].text == "Курсы в утре: нет\n\n2 из 2. Во сколько присылать план дня?"
    await tap(app, {"back": True})
    await tap(app, {"key": "markets", "choice": "yes"})
    await tap(app, {"back": True})
    await tap(app, {"key": "markets", "choice": "yes"})
    assert edits(app)[-1].text == "Курсы в утре: да\n\n2 из 2. Во сколько присылать план дня?"
    assert (await tap(app, {"key": "morning", "choice": "skip"}))[1] == {"done": True,
                                                                        "summary": "Настроил: курсы в утре."}
    assert await t.kv.get("markets_on") is True
