"""«Твоё утро»: GET /api/setup is what the screen shows — his name
from Telegram, tomorrow's day, his time and the markets switch, the markets block of the example; POST /api/setup
writes the time, the deadlines five minutes later, the name and the switch at once (one /undo takes them back) and
ends the setup. A look writes nothing. Only the one who agreed and has not finished; the context is the signed id's
and nothing else. Through the production dispatcher, a guest's production features."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import pytest
from aiohttp.test_utils import TestClient, TestServer

from planner.features.proactive.morning import build_morning
from planner.models import Item, ItemStatus, ItemType
from planner.services.access import setup, wizard
from planner.text.dates import fmt_day
from planner.webapp.server import build_app
from tests import test_access as ta
from tests.fakes import OWNER, installed, no_quotes
from tests.test_webapp_status import UID3, START, STRANGER, tma

UID, UID2 = ta.UID, ta.UID2
# the markets switch of the screen: None both ways in a copy without the feature (no switch, nothing written)
HAS = bool(installed("markets"))
ON, OFF = (True, False) if HAS else (None, None)
DONE = {"time": "08:00", "name": "Аня", "markets": ON}
OURS = ("morning_time", "deadlines_time", "call_name", "markets_on")
AS_IT_WAS = {"morning_time": "10:00", "deadlines_time": "10:05", "call_name": None, "markets_on": False}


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


async def shown(e, uid: int = UID, **signed) -> tuple[int, dict]:
    resp = await e.client.get("/api/setup", headers=tma(uid, **signed))
    return resp.status, await resp.json()


async def done(e, body: object, uid: int = UID, **signed) -> tuple[int, dict]:
    resp = await e.client.post("/api/setup", data=json.dumps(body),
                               headers={**tma(uid, **signed), "Content-Type": "application/json"})
    return resp.status, await resp.json()


async def his(ctx) -> dict:
    return {key: await ctx.kv.get(key) for key in OURS}


async def first_line(ctx, clock) -> str:
    """The head of his morning on a day with a deed."""
    await ctx.items.insert(Item(type=ItemType.TASK, title="сдать отчёт", topic="summary", all_day=True,
                                status=ItemStatus.ACTIVE, start_at=clock.now()))
    return (await build_morning(ctx, clock.today()) or "").split("\n")[0]


async def test_the_screen_gets_his_telegram_name_tomorrow_his_time_and_writes_nothing(app, clock):
    t = await ta.let_in(app, app=True)
    kv = await t.kv.all()
    tomorrow = fmt_day(clock.today() + timedelta(days=1))
    # no source answers in a test: the block is empty and the page says it in words
    assert await shown(app) == (200, {"name": "Гость", "time": "10:00", "markets": OFF, "day": tomorrow, "block": []})
    assert await t.kv.all() == kv and await t.kv.get(wizard.WIZARD) == wizard.BEGIN  # a look moves nothing
    assert (await (await app.client.get("/api/me", headers=tma(UID))).json())["wizard"] is True


async def test_the_markets_block_is_the_feature_s_own_lines_or_none_when_it_is_silent_slow_or_broken(app, monkeypatch):
    t = await ta.let_in(app, app=True)

    async def quotes(_ctx) -> str:
        return "🪙 BTC $80 322 · ETH $2 900\n💵 <b>$</b> 80,54 ₽ &amp; ко"

    async def broken(_ctx) -> str:
        raise RuntimeError("no source")

    async def slow(_ctx) -> str:
        await asyncio.sleep(5)
        return "поздно"

    t.markets_example = quotes
    assert (await shown(app))[1]["block"] == ["🪙 BTC $80 322 · ETH $2 900", "💵 $ 80,54 ₽ & ко"]  # text, no markup
    t.markets_example = broken
    assert (await shown(app))[1]["block"] == []
    monkeypatch.setattr(setup, "WAIT", 0.01)
    t.markets_example = slow
    assert (await shown(app))[1]["block"] == []
    t.markets_example = None  # an instance without the markets: no switch on the screen, and none is written
    status, body = await shown(app)
    assert (status, body["markets"], body["block"]) == (200, None, [])
    assert (await done(app, {**DONE, "markets": True}))[0] == 400 and await his(t) == AS_IT_WAS
    assert await done(app, {**DONE, "markets": None}) == (200, {"done": True})
    assert await t.kv.get("markets_on") is False and await t.kv.get("morning_time") == "08:00"


async def test_done_writes_everything_at_once_ends_the_setup_and_one_undo_takes_it_back(app, clock):
    t = await ta.let_in(app, app=True)
    assert await his(t) == AS_IT_WAS
    assert await done(app, DONE) == (200, {"done": True})
    assert await his(t) == {"morning_time": "08:00", "deadlines_time": "08:05", "call_name": "Аня",
                            "markets_on": HAS}
    assert await t.kv.get("market_morning") is True and await t.kv.get(wizard.WIZARD) == wizard.DONE
    said = "\nНастроил: имя Аня · утро в 08:00" + " · курс доллара и крипты" * HAS + ".\n"
    assert said in ta.texts(app, UID)[-1]  # the welcome
    assert (await first_line(t, clock)).startswith("☀️ <b>Аня, план на ")
    assert (await (await app.client.get("/api/me", headers=tma(UID))).json())["wizard"] is False

    sent = len(ta.to(app, UID))  # over: nothing to show, nothing to write again, not a word more in the chat
    assert (await shown(app))[0] == 409
    assert (await done(app, {"time": "09:00", "name": "Лис", "markets": OFF}))[0] == 409
    assert await t.kv.get("call_name") == "Аня" and len(ta.to(app, UID)) == sent

    await ta.say(app, UID, "/undo")
    assert await his(t) == AS_IT_WAS


async def test_an_empty_name_is_a_morning_without_one_and_a_tag_in_a_name_is_text(app, clock):
    t = await ta.let_in(app, app=True)
    assert await done(app, {"time": "10:00", "name": "  ", "markets": OFF}) == (200, {"done": True})
    assert await his(t) == {**AS_IT_WAS, "call_name": ""}
    assert (await first_line(t, clock)).startswith("☀️ <b>План на ")
    assert "\nНастроил: утро в 10:00.\n" in ta.texts(app, UID)[-1]

    two = await ta.let_in(app, UID2, app=True)
    assert await done(app, {"time": "9:00", "name": "<b>Аня", "markets": OFF}, UID2) == (200, {"done": True})
    assert await two.kv.get("call_name") == "<b>Аня" and await two.kv.get("deadlines_time") == "09:05"
    assert (await first_line(two, clock)).startswith("☀️ <b>&lt;b&gt;Аня, план на ")
    assert "\nНастроил: имя &lt;b&gt;Аня · утро в 09:00.\n" in ta.texts(app, UID2)[-1]


async def test_what_he_has_already_is_on_the_screen_and_the_summary_is_what_is_written(app):
    """The old wizard's answers (a guest midway through it on deploy day) are settings: the screen starts from
    them; «Готово» — the welcome's summary says what his base holds, not what was answered."""
    t = await ta.let_in(app, app=True)
    await t.kv.set("call_name", "Лис")
    await t.kv.set("markets_on", HAS)
    status, body = await shown(app)
    assert (status, body["name"], body["time"], body["markets"]) == (200, "Лис", "10:00", ON)
    assert await done(app, {"time": "09:00", "name": "Лис", "markets": OFF}) == (200, {"done": True})
    assert await his(t) == {"morning_time": "09:00", "deadlines_time": "09:05", "call_name": "Лис",
                            "markets_on": False}
    assert ta.texts(app, UID)[-1].startswith("Готово, это твой планер.\nНастроил: имя Лис · утро в 09:00.\n")
    assert await app.access.wizard_press(t, "morning", "08") is None


async def test_a_bad_body_writes_nothing(app):
    t = await ta.let_in(app, app=True)
    for body in ({}, [1], {"time": "08:00", "name": "Аня"}, {**DONE, "uid": UID2}, {**DONE, "time": "sun 18:00"},
                 {**DONE, "time": "25:00"}, {**DONE, "time": 8}, {**DONE, "name": "я" * 31}, {**DONE, "name": None},
                 {**DONE, "markets": "yes"}, {**DONE, "markets": 1}):
        assert (await done(app, body))[0] == 400, body
    assert await his(t) == AS_IT_WAS and await t.kv.get(wizard.WIZARD) == wizard.BEGIN


async def test_a_guest_neither_reads_nor_writes_another_s_and_a_forged_signature_is_401(app):
    one, two = await ta.let_in(app, app=True), await ta.let_in(app, UID2, app=True)
    await ta.say(app, UID3, "/start", name="Третий", username="third")
    await ta.press(app, OWNER, f"acc:ok:{UID3}")  # let in, has not agreed
    owner = await app.ctx.kv.all()
    assert await done(app, DONE) == (200, {"done": True})
    assert await his(two) == AS_IT_WAS and (await shown(app, UID2))[1]["name"] == "Гость"  # his own, untouched
    assert await his(one) != AS_IT_WAS

    for uid, status in ((UID3, 403), (STRANGER, 403), (OWNER, 409)):  # the owner has no setup: his flow is as it was
        assert (await shown(app, uid))[0] == status and (await done(app, DONE, uid))[0] == status, uid
    assert (await shown(app, UID2, token="y"))[0] == 401 and (await done(app, DONE, UID2, token="y"))[0] == 401
    resp = await app.client.post("/api/setup", data=json.dumps(DONE), headers={"Content-Type": "application/json"})
    assert resp.status == 401
    assert await his(two) == AS_IT_WAS and await app.ctx.kv.all() == owner
    assert await two.kv.get(wizard.WIZARD) == wizard.BEGIN
