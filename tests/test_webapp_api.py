"""The Mini App's HTTP server: who is asking comes only from the signed initData, the context
only from tenants.person(uid) and the same consent as bot/middleware.py; its response headers."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from planner.repo.users import User
from planner.tenants import Tenants
from planner.webapp.auth import sign_init_data
from planner.webapp.server import build_app, start_webapp, stop_webapp, watch_loop
from tests.fakes import OWNER, installed, make_env
from tests.test_tenants import tenant_of

UID = 5550001
STRANGER = 5550002
NOW = 1_800_000_000.0


def tma(user_id: int, token: str = "x") -> dict[str, str]:  # make_env's bot_token is "x"
    data = sign_init_data({"user": json.dumps({"id": user_id, "first_name": "T"}), "auth_date": str(int(NOW))}, token)
    return {"Authorization": f"tma {data}"}


def row(uid: int, *, consent: bool = True, status: str = "approved") -> User:
    return User(user_id=uid, name="Гость", username=None, status=status, blocked_until=None,
                requested_at="2026-11-01T10:00:00", request_msg_id=None, decided_by=OWNER, decided_at=None,
                consent_at="2026-11-01T10:05:00" if consent else None, revoked_at=None, last_seen=None,
                warned_at=None)


@pytest.fixture(autouse=True, scope="module")
def feature_settings():
    """The features' keys (study_hide, dividends) are registered when a context is built; this file must not lean on
    other tests having built one."""
    from planner.features import load_features
    from planner.settings import register

    for feature in load_features():
        register(*feature.settings(), group=feature.title)


# his lists: once it is on
GUEST_KEYS = {"morning_time", "deadlines_time", "monthly_time", "quiet_hours", "hints", "morning_sticker", "study_hide",
              "markets_on",
              "praise_sticker",  # a sticker for a closed deed
              "important_offsets", "important_kinds",  # the level's days and kinds are his too
              "call_name",  # and the name in his morning's first line
              "phrase_on", "phrase_themes",  # the daily phrase, his own
              "bot_pins", "plan_pin_days",  # his plan message's pin and window
              "tone", "tone_swear",  # the bot's tone, his own
              "sport"}  # his football switch; its teams and the UCL once he turns it on
for _feature, _keys in {"praise": {"praise_sticker"}, "phrase": {"phrase_on", "phrase_themes"}}.items():
    if not installed(_feature):  # keys their feature registers; the markets' and the football's are the core's
        GUEST_KEYS -= _keys


@pytest.fixture
async def web(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.tenants = Tenants(e.ctx)
    guest = await tenant_of(e.ctx, tmp_path, user_id=UID)
    users = {UID: row(UID)}
    seen: list[int] = []

    async def note_seen(uid: int) -> None:
        seen.append(uid)

    # the access table's rows (Access.users) and its last_seen (Access.seen)
    guest.access = SimpleNamespace(users=users, seen=note_seen)  # type: ignore[assignment]
    await guest.kv.set("study_group", True)  # he joined the group's study: study_hide is his (guest_settings.NEEDS)
    e.ctx.tenants.add(guest)
    client = TestClient(TestServer(build_app(e.ctx, now=lambda: NOW)))
    await client.start_server()
    try:
        yield SimpleNamespace(client=client, ctx=e.ctx, guest=guest, users=users, seen=seen)
    finally:
        await client.close()
        await guest.db.close()


async def test_the_owner_is_the_owner(web):
    await web.ctx.kv.set("owner_name", "Тест")
    resp = await web.client.get("/api/me", headers=tma(OWNER))
    assert resp.status == 200
    body = await resp.json()
    assert body == {"owner": True, "name": "Тест", "screens": ["time", "access", "all"], "intro": True,
                    "wizard": False}
    await web.ctx.kv.set("owner_name", "")
    assert (await (await web.client.get("/api/me", headers=tma(OWNER))).json())["name"] == "владелец"


async def test_a_guest_is_a_guest_in_his_own_context(web):
    resp = await web.client.get("/api/me", headers=tma(UID))
    assert resp.status == 200
    host = await web.ctx.kv.get("owner_name")  # the owner's name: «… ответит»
    assert await resp.json() == {"owner": False, "name": "Гость", "screens": ["time", "access"], "intro": True,
                                 "wizard": False, "host": host}


async def test_a_guest_in_the_app_is_seen_like_one_who_writes(web):
    """last_seen from the app too, or the guest who only uses it is wiped at 90 days."""
    await web.client.get("/api/me", headers=tma(UID))
    assert web.seen == [UID]
    await web.client.get("/api/me", headers=tma(STRANGER))  # nobody here: nothing to note
    assert web.seen == [UID]


async def test_a_failing_last_seen_does_not_cost_the_screen(web, caplog):
    async def broken(uid: int) -> None:
        raise RuntimeError("db is busy")

    web.guest.access.seen = broken
    with caplog.at_level(logging.ERROR):
        assert (await web.client.get("/api/me", headers=tma(UID))).status == 200
    assert "last_seen not written" in caplog.text


async def test_a_page_error_is_one_line_under_his_tag_for_his_bug(web, caplog):
    """The page's own error (not the network) reaches the log in a guest's tagged lines, where his /bug's
    ticket reads them; the client's text clipped and quoted; one line a minute however often «Повторить» breaks."""
    from planner import logtag
    from planner.storage import log_tag

    buffer = logtag.TagBuffer()
    logging.getLogger().addHandler(buffer)
    try:
        with caplog.at_level(logging.INFO):
            for _ in range(3):
                said = {"error": "TypeError: x\nfake line" + "y" * 900}
                assert (await post(web, "/api/error", UID, said)).status == 200
    finally:
        logging.getLogger().removeHandler(buffer)
    lines = [r.getMessage() for r in caplog.records if "page error" in r.getMessage()]
    assert len(lines) == 1 and "\n" not in lines[0] and len(lines[0]) < 400
    assert any("page error" in line for line in buffer.tail(log_tag(UID)))
    assert (await post(web, "/api/error", UID, {"error": 5})).status == 400
    assert (await post(web, "/api/error", STRANGER, {"error": "x"})).status == 403


async def test_a_guests_me_says_owner_false_and_the_owners_says_true(web):
    """The front end swaps the guest's texts (no «бот» topic, no owner's sport screen) by this one field."""
    assert (await (await web.client.get("/api/me", headers=tma(UID))).json())["owner"] is False
    assert (await (await web.client.get("/api/me", headers=tma(OWNER))).json())["owner"] is True


async def test_the_intro_is_shown_until_marked_in_his_base(web):
    await web.guest.kv.set("state:webapp_intro", True)
    assert (await (await web.client.get("/api/me", headers=tma(UID))).json())["intro"] is False
    assert (await (await web.client.get("/api/me", headers=tma(OWNER))).json())["intro"] is True


async def test_the_first_run_card_goes_away_after_the_button(web):
    """The first /api/me says intro, «Понятно» (POST /api/intro) turns it off, the other person's own."""
    async def intro(uid: int) -> bool:
        return (await (await web.client.get("/api/me", headers=tma(uid))).json())["intro"]

    assert await intro(UID) is True
    assert (await post(web, "/api/intro", UID, {})).status == 200
    assert await intro(UID) is False
    assert await intro(OWNER) is True


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": "Bearer abc"},
    {"Authorization": "tma "},
    {"Authorization": "tma garbage"},
])
async def test_no_valid_init_data_is_401(web, headers):
    resp = await web.client.get("/api/me", headers=headers)
    assert resp.status == 401
    assert "заново" in (await resp.json())["error"]


async def test_another_bots_signature_is_401(web):
    assert (await web.client.get("/api/me", headers=tma(OWNER, token="999:other"))).status == 401


async def test_a_stranger_is_403(web):
    assert (await web.client.get("/api/me", headers=tma(STRANGER))).status == 403


async def test_a_person_being_removed_is_403(web, monkeypatch):
    monkeypatch.setattr(web.ctx.tenants, "person", lambda uid: None)
    assert (await web.client.get("/api/me", headers=tma(UID))).status == 403


@pytest.mark.parametrize("bad", ["no consent", "blocked", "no row", "revoked"])
async def test_no_consent_is_403(web, bad):
    if bad == "no row":
        del web.users[UID]
    elif bad == "revoked":
        web.users[UID].revoked_at = "2026-11-02T10:00:00"
    else:
        web.users[UID] = row(UID, consent=bad != "no consent", status="blocked" if bad == "blocked" else "approved")
    assert (await web.client.get("/api/me", headers=tma(UID))).status == 403


async def test_a_query_cannot_pick_whose_context(web):
    body = await (await web.client.get(f"/api/me?user={OWNER}&uid={OWNER}", headers=tma(UID))).json()
    assert body["owner"] is False


async def test_api_headers(web):
    for headers in (tma(OWNER), {}):
        resp = await web.client.get("/api/me", headers=headers)
        assert resp.headers["Cache-Control"] == "no-store"
        assert resp.headers["Content-Security-Policy"] == "default-src 'self'; script-src 'self' https://telegram.org"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["Referrer-Policy"] == "no-referrer"


async def test_the_page_and_static_files(web):
    page = await web.client.get("/")
    assert page.status == 200 and "text/html" in page.headers["Content-Type"]
    assert "telegram-web-app.js" in await page.text()
    assert page.headers["Content-Security-Policy"].startswith("default-src 'self'")
    assert page.headers["X-Content-Type-Options"] == "nosniff"
    script = await web.client.get("/static/app.js")
    assert script.status == 200
    assert "innerHTML" not in await script.text()  # server data only through textContent
    assert (await web.client.get("/static/nope.js")).status == 404
    assert (await web.client.get("/static/%2e%2e/server.py")).status in (403, 404)


async def test_a_post_that_is_not_json_is_415(web):
    for kind in ("text/plain", "application/x-www-form-urlencoded"):
        resp = await web.client.post("/api/me", data="a=1", headers={**tma(OWNER), "Content-Type": kind})
        assert resp.status == 415


async def test_slow_loop_steps_are_logged(caplog):
    task = asyncio.create_task(watch_loop(interval=0.01, threshold=0.05))
    await asyncio.sleep(0.02)
    time.sleep(0.12)  # noqa: ASYNC251 - the blocking step the watch must see
    await asyncio.sleep(0.03)
    task.cancel()
    assert any(r.levelname == "WARNING" and "loop" in r.getMessage() for r in caplog.records)


async def test_port_zero_starts_nothing(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    assert e.ctx.settings.webapp_port == 0 and e.ctx.settings.webapp_host == "127.0.0.1"
    assert await start_webapp(e.ctx) is None
    await stop_webapp(e.ctx)  # nothing to stop: no error


async def test_a_port_starts_and_stops_the_server(db, clock, tmp_path, unused_tcp_port):
    e = await make_env(db, clock, data_dir=str(tmp_path), webapp_port=unused_tcp_port)
    e.ctx.tenants = Tenants(e.ctx)
    assert await start_webapp(e.ctx) is not None
    url = f"http://127.0.0.1:{unused_tcp_port}/"
    async with aiohttp.ClientSession() as s, s.get(url) as r:
        assert r.status == 200
    await stop_webapp(e.ctx)
    with pytest.raises(aiohttp.ClientError):
        async with aiohttp.ClientSession() as s, s.get(url):
            pass


async def test_the_guest_schema_is_his_visible_keys_only(web):
    from planner.services import rights

    body = await (await web.client.get("/api/schema", headers=tma(UID))).json()
    assert [f["key"] for f in body["fields"]] == [k for k in rights.visible_keys(web.guest) if k in GUEST_KEYS]
    assert {f["key"] for f in body["fields"]} == GUEST_KEYS
    field = {f["key"]: f for f in body["fields"]}["quiet_hours"]
    assert field["kind"] == "hours" and field["screen"] == "time" and field["title"] == "Тихие часы"
    assert set(field) == {"key", "title", "kind", "screen", "group", "doc", "row"}


async def test_the_owner_schema_is_every_editable_key(web):
    from planner.settings import editable_keys

    body = await (await web.client.get("/api/schema", headers=tma(OWNER))).json()
    assert sorted(f["key"] for f in body["fields"]) == editable_keys()
    assert all(f["kind"] for f in body["fields"])


async def test_settings_hold_his_own_values_and_never_another_persons(web):
    await web.ctx.kv.set("morning_time", "07:00")
    await web.guest.kv.set("morning_time", "09:30")
    owner = await (await web.client.get("/api/settings", headers=tma(OWNER))).json()
    guest = await (await web.client.get("/api/settings", headers=tma(UID))).json()
    assert owner["values"]["morning_time"] == "07:00" and "max_users" in owner["values"]
    assert set(guest["values"]) == GUEST_KEYS and guest["values"]["morning_time"] == "09:30"


async def test_schema_and_settings_need_the_login(web):
    for path in ("/api/schema", "/api/settings"):
        assert (await web.client.get(path)).status == 401


# --- a change goes the /settings way, «Отменить» is /undo ----------------------------------------------------------


class SpyScheduler:
    def __init__(self) -> None:
        self.calls = 0

    async def reschedule(self) -> None:
        self.calls += 1


def post(web, path: str, uid: int, body: object):
    return web.client.post(path, data=json.dumps(body), headers={**tma(uid), "Content-Type": "application/json"})


async def test_a_change_is_saved_journaled_and_moves_the_jobs(web):
    web.ctx.scheduler = SpyScheduler()
    resp = await post(web, "/api/settings", OWNER, {"key": "morning_time", "value": "07:15"})
    assert resp.status == 200
    assert await resp.json() == {"key": "morning_time", "value": "07:15", "notes": []}
    assert await web.ctx.kv.get("morning_time") == "07:15"
    groups = await web.ctx.db.fetchall("SELECT DISTINCT group_id FROM journal WHERE action = 'setting'")
    assert len(groups) == 1 and web.ctx.scheduler.calls == 1


@pytest.mark.parametrize("key", ["max_users", "guest_monthly_tokens", "evening_time", "bot_token", "nope"])
async def test_a_guest_cannot_change_what_is_not_his(web, key):
    resp = await post(web, "/api/settings", UID, {"key": key, "value": "07:00"})
    assert resp.status == 403
    assert await web.guest.kv.get("evening_time") != "07:00"


async def test_a_guest_changes_his_own_base_only(web):
    owner_before = await web.ctx.kv.get("morning_time")
    assert (await post(web, "/api/settings", UID, {"key": "morning_time", "value": "09:45"})).status == 200
    assert await web.guest.kv.get("morning_time") == "09:45"
    assert await web.ctx.kv.get("morning_time") == owner_before


async def test_the_validator_says_what_is_wrong(web):
    from planner.settings import validate_setting

    with pytest.raises(ValueError) as said:
        validate_setting("evening_time", "19.00")
    resp = await post(web, "/api/settings", OWNER, {"key": "evening_time", "value": "19.00"})
    assert resp.status == 400 and await resp.json() == {"error": str(said.value)}
    assert await web.ctx.kv.get("evening_time") != "19.00"


async def test_a_made_up_coin_is_400_with_the_chat_phrase(web):
    from planner.settings import validate_setting

    with pytest.raises(ValueError) as said:
        validate_setting("market_crypto", ["bitcoin", "sdfsdf"])
    resp = await post(web, "/api/settings", UID, {"key": "market_crypto", "value": ["bitcoin", "sdfsdf"]})
    assert resp.status == 400 and await resp.json() == {"error": str(said.value)}
    assert "sdfsdf" not in (await web.guest.kv.get("market_crypto") or [])


@pytest.mark.parametrize("body", [{"value": 1}, {"key": 5, "value": 1}, ["morning_time"], "x"])
async def test_a_malformed_change_is_400(web, body):
    assert (await post(web, "/api/settings", OWNER, body)).status == 400


async def test_a_broken_json_body_is_400(web):
    resp = await web.client.post("/api/settings", data="{", headers={**tma(OWNER), "Content-Type": "application/json"})
    assert resp.status == 400


async def test_off_for_a_list_is_empty(web):
    resp = await post(web, "/api/settings", OWNER, {"key": "deadline_offsets", "value": "off"})
    assert resp.status == 200 and await web.ctx.kv.get("deadline_offsets") == []


async def test_undo_brings_the_old_value_back(web):
    before = await web.ctx.kv.get("morning_time")
    await post(web, "/api/settings", OWNER, {"key": "morning_time", "value": "07:15"})
    resp = await post(web, "/api/undo", OWNER, {})
    assert resp.status == 200
    assert await resp.json() == {"settings": {"morning_time": before}, "stale": [], "items": [], "kept": []}
    assert await web.ctx.kv.get("morning_time") == before


async def test_undo_in_the_app_takes_back_a_chat_change_one_queue(web):
    from planner.bot.handlers_core import settings_answer

    before = await web.ctx.kv.get("evening_time")
    await settings_answer(web.ctx, "evening_time 21:10")
    body = await (await post(web, "/api/undo", OWNER, {})).json()
    assert body["settings"] == {"evening_time": before} and await web.ctx.kv.get("evening_time") == before


async def test_undo_leaves_a_key_written_since_and_says_so(web):
    await post(web, "/api/settings", OWNER, {"key": "morning_time", "value": "07:15"})
    await web.ctx.kv.set("morning_time", "06:00")  # another writer after the change
    body = await (await post(web, "/api/undo", OWNER, {})).json()
    assert body == {"settings": {}, "stale": ["morning_time"], "items": [], "kept": []}
    assert await web.ctx.kv.get("morning_time") == "06:00"


async def test_undo_with_nothing_to_undo(web):
    body = await (await post(web, "/api/undo", UID, {})).json()
    assert body == {"settings": {}, "stale": [], "items": [], "kept": []}


async def test_the_intro_mark_goes_to_his_base(web):
    assert (await post(web, "/api/intro", UID, {})).status == 200
    assert await web.guest.kv.get("state:webapp_intro") is True
    assert not await web.ctx.kv.get("state:webapp_intro")


async def test_posts_need_the_login(web):
    for path in ("/api/settings", "/api/undo", "/api/intro"):
        resp = await web.client.post(path, data="{}", headers={"Content-Type": "application/json"})
        assert resp.status == 401


async def test_logs_hold_no_values(web, caplog):
    caplog.set_level(logging.INFO)  # the level the bot logs at; aiosqlite DEBUG echoes SQL parameters
    await post(web, "/api/settings", OWNER, {"key": "morning_time", "value": "07:42"})
    await post(web, "/api/settings", OWNER, {"key": "evening_time", "value": "19.77"})
    await post(web, "/api/undo", OWNER, {})
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "morning_time" in text  # the key is logged
    assert "07:42" not in text and "19.77" not in text


async def test_a_time_key_not_in_hh_mm_is_a_text_field(web):
    """The owner may keep `sun 21:00` in morning_time through /settings; a time control would lose it."""
    await web.ctx.kv.set("morning_time", "sun 21:00")
    fields = {f["key"]: f for f in (await (await web.client.get("/api/schema", headers=tma(OWNER))).json())["fields"]}
    assert fields["morning_time"]["kind"] == "text"
    assert fields["evening_time"]["kind"] == "time"


# --- «Доступ» — each person's own numbers ------------------------------------------------------------------------

OWNER_ACCESS = {"kind", "facts", "model", "fallbacks", "calls_today", "calls_limit", "tokens_today", "tokens_month",
                "places_used", "places", "pending", "guests_tokens_today", "guests_tokens_limit"}


def named(name: str, model: str):
    return SimpleNamespace(name=name, paid=True, model=model)


async def test_access_for_the_owner_is_his_model_calls_tokens_and_places(web):
    llm = web.ctx.llm
    llm.providers = {"anthropic": named("anthropic", "claude-haiku-5-5"),
                     "gigachat": named("gigachat", "GigaChat-3-Ultra")}
    llm.paid_order = ["anthropic", "gigachat"]
    llm.paid_today = 41
    today = web.ctx.clock.today()
    await web.ctx.usage.add_tokens(today, "m", 100_000, 82_000)
    await web.ctx.usage.add_tokens(today.replace(day=1), "m", 1_000, 1_000)
    await web.guest.usage.add_tokens(today, "m", 8_000, 4_000)
    await web.ctx.kv.set("max_users", 5)
    web.ctx.access = SimpleNamespace(places_left=lambda: _done(3), users={})
    body = await (await web.client.get("/api/access", headers=tma(OWNER))).json()
    assert set(body) == OWNER_ACCESS
    assert body["kind"] == "owner" and body["model"] == "Claude Haiku" and body["fallbacks"] == ["GigaChat-3-Ultra"]
    assert (body["calls_today"], body["calls_limit"]) == (41, web.ctx.settings.paid_daily_limit)
    assert body["tokens_today"] == 182_000 and body["tokens_month"] >= 184_000
    assert (body["places_used"], body["places"], body["pending"]) == (2, 5, 0)
    assert (body["guests_tokens_today"], body["guests_tokens_limit"]) == (12_000, 40_000 * 5)  # daily × places


async def _done(value):
    return value


async def test_the_model_is_the_primary_provider_of_llm_order_not_a_constant(web):
    llm = web.ctx.llm
    llm.providers = {"anthropic": named("anthropic", "claude-opus-5-5"),
                     "gigachat": named("gigachat", "GigaChat-3-Ultra")}
    llm.paid_order = ["gigachat", "anthropic"]
    web.ctx.access = SimpleNamespace(places_left=lambda: _done(4), users={})
    body = await (await web.client.get("/api/access", headers=tma(OWNER))).json()
    assert body["model"] == "GigaChat-3-Ultra" and body["fallbacks"] == ["Claude Opus"]
    llm.providers, llm.paid_order = {}, []
    body = await (await web.client.get("/api/access", headers=tma(OWNER))).json()
    assert body["model"] is None and body["fallbacks"] == []


async def test_access_for_a_guest_is_his_percent_of_his_own_limits_only(web):
    from planner.tenants import DAILY_TOKENS, MONTHLY_TOKENS

    for llm in (web.ctx.llm, web.guest.llm):  # a person's LLM runs over the owner's providers (tenants.tenant_llm)
        llm.providers, llm.paid_order = {"anthropic": named("anthropic", "claude-haiku-5-5")}, ["anthropic"]
    today = web.ctx.clock.today()
    await web.guest.usage.add_tokens(today, "m", DAILY_TOKENS // 4, DAILY_TOKENS // 4)
    await web.ctx.usage.add_tokens(today, "m", 999_000, 1_000)  # the owner's tokens are not his business
    resp = await web.client.get("/api/access", headers=tma(UID))
    body = await resp.json()
    # no owner's field, no one else's number; `facts`, `study` and `asks` are his own main screen's
    assert set(body) == {"kind", "model", "today_pct", "month_pct", "facts", "study", "asks"}
    assert body["kind"] == "beta" and body["model"] == "Claude Haiku"
    assert body["today_pct"] == 50 and body["month_pct"] == round(100 * (DAILY_TOKENS // 2) / MONTHLY_TOKENS)
    text = json.dumps(body)
    assert "999" not in text and "calls" not in text and "places" not in text


async def test_a_guests_month_percent_follows_the_owners_monthly_setting(web):
    from planner.tenants import tenant_llm

    web.guest.llm = tenant_llm(web.ctx, web.guest.usage, UID)  # the real ceilings, as the registry builds them
    web.guest.llm.providers = {"anthropic": named("anthropic", "claude-haiku-5-5")}
    web.guest.llm.paid_order = ["anthropic"]
    await web.guest.usage.add_tokens(web.ctx.clock.today(), "m", 2_000, 500)
    body = await (await web.client.get("/api/access", headers=tma(UID))).json()
    assert body["month_pct"] == 0  # 2 500 of a million
    await web.ctx.kv.set("guest_monthly_tokens", "10000")
    body = await (await web.client.get("/api/access", headers=tma(UID))).json()
    assert body["month_pct"] == 25  # the same tokens against the owner's new ceiling, at once


async def test_access_needs_the_login(web):
    assert (await web.client.get("/api/access")).status == 401


# --- «Все настройки» — the owner's screen -----------------------------------------------------------------------


async def test_the_all_settings_screen_is_the_owners_only(web):
    from planner.settings import editable_keys

    assert (await web.client.get("/api/schema?screen=all", headers=tma(UID))).status == 403
    assert (await web.client.get("/api/schema?screen=all")).status == 401
    resp = await web.client.get("/api/schema?screen=all", headers=tma(OWNER))
    assert resp.status == 200
    assert sorted(f["key"] for f in (await resp.json())["fields"]) == editable_keys()
    assert (await web.client.get("/api/schema?screen=time", headers=tma(UID))).status == 200  # his own screen


async def test_a_json_field_is_sent_as_text_and_parsed_by_the_server(web):
    pair = {"key": "eng", "title": "английский", "day": "mon", "start": "10:00", "end": "11:30", "every": "week"}
    resp = await post(web, "/api/settings", OWNER, {"key": "classes", "value": json.dumps([pair])})
    assert resp.status == 200 and (await resp.json())["value"] == [pair]
    assert await web.ctx.kv.get("classes") == [pair]


async def test_a_change_made_on_a_stale_list_is_409_with_the_list_as_it_is_now(web):
    """✕ of a pair sends the list it was pressed on («was»); a pair added in the chat since is not lost."""
    a = {"key": "eng", "title": "английский", "day": "mon", "start": "10:00", "end": "11:30", "every": "week"}
    b = {**a, "key": "mat", "title": "матан", "day": "thu"}
    c = {**a, "key": "phy", "title": "физика", "day": "fri"}
    await web.ctx.kv.set("classes", [a, b, c])  # the chat added c after the screen drew [a, b]
    resp = await post(web, "/api/settings", OWNER, {"key": "classes", "value": [b], "was": [a, b]})
    assert resp.status == 409
    assert (await resp.json())["value"] == [a, b, c]
    assert await web.ctx.kv.get("classes") == [a, b, c]
    resp = await post(web, "/api/settings", OWNER, {"key": "classes", "value": [b, c], "was": [a, b, c]})
    assert resp.status == 200 and await web.ctx.kv.get("classes") == [b, c]


@pytest.mark.parametrize("text", ["[{broken", ""])
async def test_a_broken_json_is_400_and_nothing_is_saved(web, text):
    before = await web.ctx.kv.get("classes")
    resp = await post(web, "/api/settings", OWNER, {"key": "classes", "value": text})
    assert resp.status == 400 and (await resp.json())["error"]
    assert await web.ctx.kv.get("classes") == before


async def test_a_valid_json_the_rule_refuses_says_the_rules_words(web):
    from planner.settings import validate_setting

    with pytest.raises(ValueError) as said:
        validate_setting("classes", [{"key": "x"}])
    resp = await post(web, "/api/settings", OWNER, {"key": "classes", "value": '[{"key": "x"}]'})
    assert resp.status == 400 and (await resp.json())["error"] == str(said.value)


async def test_the_warnings_of_a_keys_hook_come_back_as_notes(web):
    async def hook(_ctx):
        return "план перерисуется в summary и itmo"

    web.ctx.setting_hooks.setdefault("plan_source", []).append(hook)
    resp = await post(web, "/api/settings", OWNER, {"key": "plan_source", "value": "pin"})
    assert resp.status == 200 and (await resp.json())["notes"] == ["план перерисуется в summary и itmo"]


async def test_an_alert_threshold_takes_a_fraction_as_text(web):
    resp = await post(web, "/api/settings", OWNER, {"key": "market_alert_pct", "value": "2,5"})
    assert resp.status == 200 and (await resp.json())["value"] == 2.5


# --- screens by `screen` in the registry, rows and weekdays -----------------------------------------------------


async def screen_keys(web, uid: int, screen: str) -> set[str]:
    resp = await web.client.get(f"/api/schema?screen={screen}", headers=tma(uid))
    assert resp.status == 200
    return {f["key"] for f in (await resp.json())["fields"]}


async def test_the_study_screen_is_the_owners_study_keys_and_the_guests_study_hide(web):
    assert await screen_keys(web, OWNER, "study") == {"class_links", "myitmo_hide", "lab_day", "study_hide"}
    assert await screen_keys(web, UID, "study") == {"study_hide"}


async def test_a_rows_field_says_its_row_format(web):
    body = await (await web.client.get("/api/schema?screen=study", headers=tma(OWNER))).json()
    fields = {f["key"]: f for f in body["fields"]}
    assert (fields["class_links"]["kind"], fields["class_links"]["row"]) == ("rows", "link")
    assert (fields["myitmo_hide"]["kind"], fields["myitmo_hide"]["row"]) == ("rows", "text")
    assert fields["lab_day"]["row"] == ""


async def test_a_hide_rule_is_added_and_removed_as_a_row_and_kept_as_before(web):
    await web.ctx.kv.set("myitmo_hide", ["физкультура"])
    resp = await post(web, "/api/settings", OWNER, {"key": "myitmo_hide", "value": ["физкультура", "чт python лаба"]})
    assert resp.status == 200 and await web.ctx.kv.get("myitmo_hide") == ["физкультура", "чт python лаба"]
    assert (await post(web, "/api/settings", OWNER, {"key": "myitmo_hide", "value": ["чт python лаба"]})).status == 200
    assert await web.ctx.kv.get("myitmo_hide") == ["чт python лаба"]
    resp = await post(web, "/api/settings", OWNER, {"key": "myitmo_hide", "value": "чт python лаба; физра"})
    assert resp.status == 200
    assert await web.ctx.kv.get("myitmo_hide") == ["чт python лаба", "физра"]  # the chat's «;» form still works


async def test_a_team_row_is_parsed_and_a_broken_one_is_the_rules_words(web):
    from planner.settings import validate_setting

    await web.ctx.kv.set("sport_teams", [{"name": "Севилья", "id": 102}])
    value = [{"name": "Севилья", "id": 102}, "Арсенал: 101"]
    resp = await post(web, "/api/settings", OWNER, {"key": "sport_teams", "value": value})
    assert resp.status == 200
    assert await web.ctx.kv.get("sport_teams") == [{"name": "Севилья", "id": 102}, {"name": "Арсенал", "id": 101}]
    with pytest.raises(ValueError) as said:
        validate_setting("sport_teams", ["Арсенал:x"])
    resp = await post(web, "/api/settings", OWNER, {"key": "sport_teams", "value": ["Арсенал:x"]})
    assert resp.status == 400 and await resp.json() == {"error": str(said.value)}


async def test_a_class_link_row_is_an_object_entry(web):
    value = {"Матанализ (лекция)": "https://example.org/x"}
    assert (await post(web, "/api/settings", OWNER, {"key": "class_links", "value": value})).status == 200
    assert await web.ctx.kv.get("class_links") == value
    resp = await post(web, "/api/settings", OWNER, {"key": "class_links", "value": {"Матанализ": "ftp://x"}})
    assert resp.status == 400 and "https://" in (await resp.json())["error"]


async def test_a_guest_hides_a_word_in_his_own_base(web):
    resp = await post(web, "/api/settings", UID, {"key": "study_hide", "value": ["физра"]})
    assert resp.status == 200 and await web.guest.kv.get("study_hide") == ["физра"]
    assert not await web.ctx.kv.get("study_hide")


async def test_gym_days_are_sent_as_a_list_of_days(web):
    assert (await post(web, "/api/settings", OWNER, {"key": "gym_days", "value": ["mon", "fri"]})).status == 200
    assert await web.ctx.kv.get("gym_days") == ["mon", "fri"]


async def test_a_guest_who_said_no_to_study_has_no_study_key(web):
    await web.guest.kv.set("study_group", False)
    assert await screen_keys(web, UID, "study") == set()
    assert "study_hide" not in (await (await web.client.get("/api/settings", headers=tma(UID))).json())["values"]


# --- «Память» ---------------------------------------------------------------------------------------------

MINE = [{"text": "зал теперь вт и чт", "at": "2026-11-01"}, {"text": "по средам занят", "at": "2026-11-02"}]
HIS = [{"text": "кофе без сахара", "at": "2026-11-03"}]


async def get_memory(web, uid: int):
    return await web.client.get("/api/memory", headers=tma(uid))


async def test_memory_is_his_own_facts_only(web):
    await web.ctx.kv.set("memory_facts", [dict(f) for f in MINE])
    await web.guest.kv.set("memory_facts", [dict(f) for f in HIS])
    await web.guest.kv.set("class_links", {"Матан (лекция)": "https://example.org/a", "Физика": "https://example.org/b"})
    guest = await (await get_memory(web, UID)).json()
    assert guest["facts"] == [{"n": 1, "text": "кофе без сахара", "at": "03.11", "inferred": False}]
    assert guest["links"] == 2
    owner = await (await get_memory(web, OWNER)).json()
    assert owner["facts"] == [{"n": 1, "text": "зал теперь вт и чт", "at": "01.11", "inferred": False},
                              {"n": 2, "text": "по средам занят", "at": "02.11", "inferred": False}]
    assert owner["links"] == 0


async def test_a_fact_s_date_is_day_and_month_and_the_year_only_when_it_is_another(web):
    """«24.11», another year «24.11.2025», never the ISO string; a date that is not one is no text at all."""
    year = web.ctx.clock.today().year
    await web.ctx.kv.set("memory_facts", [{"text": "раз", "at": f"{year}-11-24"}, {"text": "два", "at": "2025-11-24"},
                                          {"text": "три", "at": "давно"}, {"text": "четыре"}])
    body = await (await get_memory(web, OWNER)).json()
    assert [f["at"] for f in body["facts"]] == ["24.11", "24.11.2025" if year != 2025 else "24.11", "", ""]
    assert not re.search(r"\d{4}-\d{2}-\d{2}", json.dumps(body))


async def test_what_the_bot_noticed_is_a_section_of_its_own_and_keeps_its_number(web):
    """«Заметил сам» apart from «Просил запомнить»; a fact's number is the one of the whole list (forget by it)."""
    await web.ctx.kv.set("memory_facts", [{"text": "пишет вечером", "at": "2026-11-01", "source": "inferred"},
                                          *[dict(f) for f in MINE]])
    body = await (await get_memory(web, OWNER)).json()
    assert [f["n"] for f in section(body, "facts")["facts"]] == [1, 2]
    assert section(body, "facts")["title"] == "Просил запомнить"
    assert section(body, "noticed") == {"id": "noticed", "title": "Заметил сам", "facts": [
        {"n": 3, "text": "пишет вечером", "at": "01.11", "inferred": True}]}
    assert len(body["facts"]) == 3  # the whole list, as before


def put_about(ctx, text: str) -> None:
    about = Path(ctx.path("about.md"))
    about.parent.mkdir(parents=True, exist_ok=True)
    about.write_text(text, encoding="utf-8")


def section(body: dict, sid: str) -> dict:
    return next(s for s in body["sections"] if s["id"] == sid)


async def test_the_owner_sees_every_section_with_his_profile(web, caplog):
    import logging

    secret = "Люблю вишнёвый пирог"
    put_about(web.ctx, secret)
    await web.ctx.kv.set("gym_days", ["mon", "fri"])
    with caplog.at_level(logging.INFO):
        body = await (await get_memory(web, OWNER)).json()
    ids = [s["id"] for s in body["sections"]]
    assert ids == ["facts", "noticed", "profile", "notes", "sees"]  # no «Привычки из настроек»
    assert section(body, "profile")["text"] == secret
    assert secret not in caplog.text and "пирог" not in caplog.text  # the log holds counts, never the profile
    assert "Привычки" not in json.dumps(body, ensure_ascii=False)
    assert "вишнёв" not in json.dumps(section(body, "sees"), ensure_ascii=False)
    assert section(body, "notes")["lines"] == []


async def test_a_guest_has_no_profile_and_never_the_owners_about(web):
    put_about(web.ctx, "секрет владельца")
    body = await (await get_memory(web, UID)).json()
    ids = [s["id"] for s in body["sections"]]
    assert "profile" not in ids and ids[0] == "facts" and len(ids) >= 2
    assert "секрет владельца" not in json.dumps(body, ensure_ascii=False)


async def test_notes_of_ninety_days_are_listed(web):
    from planner.models import Item, ItemStatus, ItemType

    await web.guest.items.insert(Item(title="идея: купить гитару", type=ItemType.NOTE, status=ItemStatus.ACTIVE,
                                      created_at=web.guest.clock.now()))
    body = await (await get_memory(web, UID)).json()
    assert any("гитару" in line for line in section(body, "notes")["lines"])


async def test_forget_one_and_undo_brings_it_back(web, caplog):
    await web.guest.kv.set("memory_facts", [dict(f) for f in MINE])
    with caplog.at_level(logging.INFO):
        resp = await post(web, "/api/memory", UID, {"forget": 2, "text": "по средам занят"})
    assert resp.status == 200 and (await resp.json())["forgot"] == "по средам занят"
    assert [f["text"] for f in await web.guest.kv.get("memory_facts")] == ["зал теперь вт и чт"]
    assert "средам" not in caplog.text and "зал" not in caplog.text
    await post(web, "/api/undo", UID, {})
    assert await web.guest.kv.get("memory_facts") == MINE


async def test_forget_with_a_stale_text_is_409_and_deletes_nothing(web):
    await web.ctx.kv.set("memory_facts", [dict(f) for f in MINE])
    resp = await post(web, "/api/memory", OWNER, {"forget": 1, "text": "по средам занят"})
    assert resp.status == 409 and (await resp.json())["error"] == "список поменялся, обнови"
    assert await web.ctx.kv.get("memory_facts") == MINE


async def test_forget_all_then_undo(web):
    await web.ctx.kv.set("memory_facts", [dict(f) for f in MINE])
    await web.guest.kv.set("memory_facts", [dict(f) for f in HIS])
    resp = await post(web, "/api/memory", OWNER, {"forget": "all"})
    assert resp.status == 200 and await web.ctx.kv.get("memory_facts") == []
    assert await web.guest.kv.get("memory_facts") == HIS  # his own list only
    await post(web, "/api/undo", OWNER, {})
    assert await web.ctx.kv.get("memory_facts") == MINE


@pytest.mark.parametrize("body", [{}, {"forget": 0, "text": "x"}, {"forget": "some"}, {"forget": 1},
                                  {"forget": True, "text": "x"}, {"forget": 1.5, "text": "x"}])
async def test_a_bad_forget_is_400_and_changes_nothing(web, body):
    await web.ctx.kv.set("memory_facts", [dict(f) for f in MINE])
    assert (await post(web, "/api/memory", OWNER, body)).status == 400
    assert await web.ctx.kv.get("memory_facts") == MINE


async def test_memory_needs_the_signed_door(web):
    assert (await web.client.get("/api/memory")).status == 401
    assert (await get_memory(web, STRANGER)).status == 403


async def test_the_whole_schema_marks_the_study_keys_for_the_main_screens_row(web):
    """The main screen shows «Учёба» when a key of the study screen is among his; none, no row."""
    async def marked(uid):
        fields = (await (await web.client.get("/api/schema", headers=tma(uid))).json())["fields"]
        return {f["key"] for f in fields if f["screen"] == "study"}

    assert await marked(OWNER) == {"class_links", "myitmo_hide", "lab_day", "study_hide"}
    assert await marked(UID) == {"study_hide"}
    await web.guest.kv.set("study_group", False)
    assert await marked(UID) == set()


async def test_the_gym_days_are_weekday_chips_and_the_tickers_rows(web):
    body = await (await web.client.get("/api/schema?screen=sport", headers=tma(OWNER))).json()
    assert {f["key"]: f["kind"] for f in body["fields"]}["gym_days"] == "weekdays"
    body = await (await web.client.get("/api/schema?screen=money", headers=tma(OWNER))).json()
    kinds = {f["key"]: f["kind"] for f in body["fields"]}
    assert kinds["market_shares"] == kinds["market_crypto"] == kinds["market_currencies"] == "rows"


async def test_the_crypto_threshold_takes_a_comma_too(web):
    resp = await post(web, "/api/settings", OWNER, {"key": "market_alert_crypto_pct", "value": "2,5"})
    assert resp.status == 200 and (await resp.json())["value"] == 2.5


# --- «Люди»: the owner's list and «Пустить» / «Отклонить», a guest gets 403 ---

@pytest.fixture
async def people(db, clock, tmp_path):
    """The real access table through the production dispatcher (tests/test_access.py): one person is in with tokens,
    one waits, a third is revoked with his data kept, one was rejected."""
    from tests import test_access as ta

    e = await ta.started(await ta.live_env(db, clock, data_dir=str(tmp_path)))
    await ta.make_access(e, tmp_path, features=[])
    await ta.four_people(e)
    e.client = TestClient(TestServer(build_app(e.ctx, now=lambda: NOW)))
    await e.client.start_server()
    try:
        yield e
    finally:
        await e.client.close()
        await ta.stopped(e)


def decide(e, uid: int, body: object):
    return e.client.post("/api/people", data=json.dumps(body), headers={**tma(uid), "Content-Type": "application/json"})


async def test_people_is_the_owners_only(people):
    from tests.test_access import UID2

    assert (await people.client.get("/api/people", headers=tma(UID))).status == 403
    resp = await decide(people, UID, {"uid": UID2, "action": "ok"})
    assert resp.status == 403 and people.access.users[UID2].status == "pending"
    assert (await people.client.get("/api/people")).status == 401
    assert (await people.client.get("/api/people", headers=tma(STRANGER))).status == 403


async def test_people_shows_places_tokens_and_the_people_in_and_waiting(people):
    from tests.test_access import UID2

    body = await (await people.client.get("/api/people", headers=tma(OWNER))).json()
    assert body == {"loaded": True, "places_used": 2, "places": 5, "room": True,
                    "guests_tokens_today": 12345, "guests_tokens_limit": body["guests_tokens_limit"],
                    "people": [{"uid": UID, "name": "Гость", "status": "in", "since": "16.10", "tokens_month": 12345,
                                "days_14": 0, "cost_month_usd": 0.0},
                               {"uid": UID2, "name": "Сосед", "status": "pending", "since": "16.10",
                                "tokens_month": None}],
                    "revoked": 1, "blocked": 1,
                    "waits": [{"kind": "pending", "uid": UID2, "name": "Сосед", "n": 1}],
                    "usage": {"people": 1, "active_week": 0, "tokens_month": 12345, "cost_month_usd": 0.0,
                              "errors_week": 0, "features": {}, "funnel": None}, "tasks": None}


async def test_admin_waits_name_refusals_and_limits_of_today_and_counts_no_text(people):
    """«Админка»: three refusals today and a limit hit are lines by name, as the
    bot's own lines; the totals are counts of usage_events and llm_tokens, never a deed or a message."""
    mate = people.ctx.tenants.get(UID)
    for _ in range(3):
        await mate.metrics.note("model", "refused")
    await mate.metrics.note("limit", "tokens")
    await mate.metrics.note("capture", "recorded")
    await mate.metrics.note("error", "keyerror_text")
    await mate.usage.add_tokens(people.ctx.clock.today(), "claude-haiku-5-5", 1_000_000, 0)
    body = await (await people.client.get("/api/people", headers=tma(OWNER))).json()
    assert sorted((w["kind"], w["name"], w["n"]) for w in body["waits"]) == [
        ("limit", "Гость", 1), ("pending", "Сосед", 1), ("refused", "Гость", 3)]
    assert body["usage"]["active_week"] == 1 and body["usage"]["errors_week"] == 1
    assert body["usage"]["cost_month_usd"] == 0.1 and body["usage"]["tokens_month"] == 1_012_345
    assert "keyerror" not in json.dumps(body["usage"])  # an error is a count here, its type stays in /status


async def test_the_owner_revokes_or_wipes_from_the_app_as_users_does_and_a_guest_cannot(people):
    """«Отозвать» keeps his folder 30 days, «Стереть» takes it; both are Access.revoke, /users' own path. The
    owner himself and a guest's request are refused."""
    mate_dir = people.ctx.tenants.get(UID).db.path
    resp = await decide(people, UID, {"uid": UID, "action": "revoke"})
    assert resp.status == 403 and people.access.users[UID].status == "approved"
    assert (await decide(people, OWNER, {"uid": OWNER, "action": "wipe"})).status == 400
    resp = await decide(people, OWNER, {"uid": UID, "action": "revoke"})
    assert resp.status == 200 and people.access.users[UID].revoked_at is not None
    assert Path(mate_dir).parent.exists(), "revoked, his data waits 30 days"
    again = await (await decide(people, OWNER, {"uid": UID, "action": "wipe"})).json()
    assert again["done"] == "его уже нет в планере"  # revoked already: nothing to wipe from here


async def test_the_funnel_is_shown_only_for_three_people_or_more(people):
    from tests.test_access import UID3, let_in

    body = await (await people.client.get("/api/people", headers=tma(OWNER))).json()
    assert body["usage"]["funnel"] is None  # one person in: his own numbers would be the «total»
    await people.ctx.kv.set("max_users", 6)
    await people.access.unblock(UID3)
    for uid in (UID3, 5550009):
        await let_in(people, uid)
    body = await (await people.client.get("/api/people", headers=tma(OWNER))).json()
    assert body["usage"]["people"] == 3
    assert body["usage"]["funnel"] == {"agreed": 3, "recorded": 0, "week_old": 0, "alive_d7": 0}


async def test_a_base_closed_meanwhile_leaves_him_out_not_the_screen(people, monkeypatch):
    """A /forget or «Отозвать» while «Админка» loads: his base is gone, the owner still sees the requests."""
    from planner.services import people_stats

    async def closed(*_a, **_k):
        raise RuntimeError("closed")

    monkeypatch.setattr(people_stats, "person", closed)
    resp = await people.client.get("/api/people", headers=tma(OWNER))
    body = await resp.json()
    assert resp.status == 200 and body["usage"]["people"] == 0 and body["waits"][0]["kind"] == "pending"


async def test_tasks_come_from_devpulse_and_its_failure_is_no_block(people):
    """«Задачи»: the feature's view through ctx.extras (the core never imports it); its failure leaves the
    rest of «Админка» as it is."""
    async def board(_ctx):
        return {"github": {"prs": [], "ready": 0, "drafts": 0, "merged_week": 3, "issues": 5}, "waiting": False}

    async def broken(_ctx):
        raise RuntimeError("GitHub")

    assert (await (await people.client.get("/api/people", headers=tma(OWNER))).json())["tasks"] is None
    people.ctx.extras["dev_tasks"] = board
    body = await (await people.client.get("/api/people", headers=tma(OWNER))).json()
    assert body["tasks"]["github"]["merged_week"] == 3
    people.ctx.extras["dev_tasks"] = broken
    body = await (await people.client.get("/api/people", headers=tma(OWNER))).json()
    assert body["tasks"] is None and body["places"] == 5


async def test_a_long_name_goes_whole_up_to_32_and_no_name_is_said(people):
    """The page's CSS cuts a name with «…», the server sends up to 32 signs."""
    from tests.test_access import UID2

    people.access.users[UID2].name = "Сосед-по-лестничной-клетке" + "я" * 20
    people.access.users[UID].name = ""
    found = (await (await people.client.get("/api/people", headers=tma(OWNER))).json())["people"]
    assert [p["name"] for p in found] == ["без имени", "Сосед-по-лестничной-клетке" + "я" * 6]


async def test_the_main_screen_gets_the_count_of_his_facts_and_a_guest_his_study(web):
    """«Память · 3 факта» and a guest's «Учёба» row come with /api/access; the owner's study is his keys."""
    web.ctx.access = SimpleNamespace(places_left=lambda: _done(4), users={})
    await web.ctx.kv.set("memory_facts", [{"text": "раз", "at": "2026-11-01"}, {"text": "два", "at": "2026-11-02"}])
    owner = await (await web.client.get("/api/access", headers=tma(OWNER))).json()
    assert owner["facts"] == 2 and "study" not in owner
    await web.guest.kv.set("study_group", False)
    guest = await (await web.client.get("/api/access", headers=tma(UID))).json()
    assert guest["facts"] == 0 and guest["study"] == "empty"  # no pairs yet: the screen is there, with its hint
    await web.guest.kv.set("study_group", True)
    assert (await (await web.client.get("/api/access", headers=tma(UID))).json())["study"] == "group"


async def test_let_in_from_the_app_is_decide_ok_and_he_gets_the_consent(people, caplog):
    from planner.services import access as acc
    from planner.storage import log_tag
    from tests.test_access import UID2, said, to

    with caplog.at_level(logging.INFO):
        resp = await decide(people, OWNER, {"uid": UID2, "action": "ok"})
    assert resp.status == 200 and await resp.json() == {"done": "пустил"}
    assert people.access.users[UID2].status == "approved"
    consent = to(people, UID2)[-1]
    assert consent.text == said(acc.LET_IN_NO_APP)  # the short «пустили», no address in this env
    assert [b.text for r in consent.reply_markup.inline_keyboard for b in r] == ["Здесь, в чате"]
    assert log_tag(UID2) in caplog.text and "Сосед" not in caplog.text and str(UID2) not in caplog.text
    again = await decide(people, OWNER, {"uid": UID2, "action": "ok"})  # the card's or the app's second tap
    assert again.status == 409 and (await again.json())["error"] == "заявки уже нет"


async def test_no_place_is_400_and_he_still_waits(people):
    from planner.services import access as acc
    from tests.test_access import UID2

    await people.ctx.kv.set("max_users", 2)
    resp = await decide(people, OWNER, {"uid": UID2, "action": "ok"})
    assert resp.status == 400 and (await resp.json())["error"] == acc.NO_PLACE and "мест нет" in acc.NO_PLACE
    assert people.access.users[UID2].status == "pending"
    assert (await (await people.client.get("/api/people", headers=tma(OWNER))).json())["room"] is False


async def test_reject_from_the_app_is_decide_no(people):
    from planner.services import access as acc
    from tests.test_access import UID2, said, texts

    resp = await decide(people, OWNER, {"uid": UID2, "action": "no"})
    assert resp.status == 200 and await resp.json() == {"done": "отклонил"}
    assert people.access.users[UID2].status == "blocked" and texts(people, UID2)[-1] == said(acc.REJECTED)
    body = await (await people.client.get("/api/people", headers=tma(OWNER))).json()
    assert [p["uid"] for p in body["people"]] == [UID] and body["blocked"] == 2


@pytest.mark.parametrize("body", [{"uid": 0, "action": "ban"}, {"action": "ok"}, {"uid": "x", "action": "ok"},
                                  {"uid": True, "action": "ok"}, [], {"uid": 0, "action": "full"}])
async def test_only_let_in_and_reject_are_in_the_app(people, body):
    from tests.test_access import UID2

    if isinstance(body, dict) and body.get("uid") == 0:
        body = {**body, "uid": UID2}
    assert (await decide(people, OWNER, body)).status == 400
    assert people.access.users[UID2].status == "pending"


async def test_access_counts_the_waiting_requests_for_the_owner_only(people):
    """«мест занято 2 из 5 · ждут 2» — the same count as people_view's; a guest's answer has no such field."""
    from tests.test_access import UID2

    assert UID2 in people.access.users and people.access.users[UID2].status == "pending"
    people.access.users[999] = SimpleNamespace(status="pending")
    body = await (await people.client.get("/api/access", headers=tma(OWNER))).json()
    assert (body["places_used"], body["places"], body["pending"]) == (2, 5, 2)
    assert "pending" not in await (await people.client.get("/api/access", headers=tma(UID))).json()


async def test_access_pending_is_zero_without_the_access_table(web):
    web.ctx.access = None
    body = await (await web.client.get("/api/access", headers=tma(OWNER))).json()
    assert body["pending"] == 0


async def test_who_looked_is_his_own_rows_and_never_the_owners_section(web, tmp_path):
    """A guest sees «Кто заглядывал» from his own base; a second guest sees none of the first one's rows; the owner
    has no such section."""
    from planner.services import access_log
    from tests.test_tenants import tenant_of

    other = await tenant_of(web.ctx, tmp_path, user_id=UID + 7)
    other.access = SimpleNamespace(users={UID + 7: row(UID + 7)})  # type: ignore[assignment]
    web.users[UID + 7] = row(UID + 7)
    web.ctx.tenants.add(other)
    try:
        await access_log.record(web.guest.db, web.guest.clock.now(), who="owner", what="base", why="утро не пришло")
        mine = section(await (await get_memory(web, UID)).json(), "looked")
        assert mine["title"] == "Кто заглядывал" and len(mine["lines"]) == 1 and "утро не пришло" in mine["lines"][0]
        assert section(await (await get_memory(web, UID + 7)).json(), "looked")["lines"] == []
        owner = await (await get_memory(web, OWNER)).json()
        assert "looked" not in [s["id"] for s in owner["sections"]]
        graph = await (await web.client.get("/api/memory/graph", headers=tma(UID))).json()  # the map screen reads this
        assert len(graph["looked"]["lines"]) == 1 and "утро не пришло" in graph["looked"]["lines"][0]
        other_graph = await (await web.client.get("/api/memory/graph", headers=tma(UID + 7))).json()
        assert other_graph["looked"]["lines"] == []
        assert "looked" not in await (await web.client.get("/api/memory/graph", headers=tma(OWNER))).json()
    finally:
        await other.db.close()
