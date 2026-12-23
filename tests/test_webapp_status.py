"""The Mini App's «только статус» path: a signed person with no context
asks GET /api/status and POST /api/consent, nothing else. The status comes from the access table in memory (no base
opened, no context built); consent is the chat's «Согласен» itself; limits per uid and on the whole path."""

from __future__ import annotations

import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from planner.services import access as acc
from planner.services.access import decisions
from planner.webapp import server
from planner.webapp.auth import sign_init_data
from planner.webapp.server import build_app
from tests import test_access as ta
from tests.fakes import CHAT, OWNER
from tests.test_access_cleanup import record_ids, sent_id

UID, UID2, UID3, UID4 = ta.UID, ta.UID2, 5550003, 5550004
STRANGER = 5559999
START = 1_800_000_000.0


class Clock:
    def __init__(self) -> None:
        self.t = START

    def __call__(self) -> float:
        return self.t


def tma(uid: int, at: float = START, token: str = "x") -> dict[str, str]:
    data = sign_init_data({"user": json.dumps({"id": uid, "first_name": "T"}), "auth_date": str(int(at))}, token)
    return {"Authorization": f"tma {data}"}


@pytest.fixture
async def app(db, clock, tmp_path):
    """The real access table through the production dispatcher: one person is in, one waits, one is let in and has not
    agreed, one was rejected."""
    e = await ta.started(await ta.live_env(db, clock, data_dir=str(tmp_path)))
    await ta.make_access(e, tmp_path, features=[])
    await ta.let_in(e, UID)
    await ta.say(e, UID2, "/start", name="Сосед", username="sosed")
    await ta.say(e, UID3, "/start", name="Третий", username="third")
    await ta.press(e, OWNER, f"acc:ok:{UID3}")
    await ta.say(e, UID4, "/start", name="Кот", username="cat")
    await ta.press(e, OWNER, f"acc:no:{UID4}")
    e.now = Clock()
    e.client = TestClient(TestServer(build_app(e.ctx, now=e.now)))
    await e.client.start_server()
    try:
        yield e
    finally:
        await e.client.close()
        await ta.stopped(e)


async def status(e, uid: int, *, step: float = 2.0) -> tuple[int, dict]:
    e.now.t += step  # past the 2 s gap of the one before
    resp = await e.client.get("/api/status", headers=tma(uid, e.now.t))
    return resp.status, await resp.json()


async def consent(e, uid: int, body: object = None, *, step: float = 2.0):
    e.now.t += step
    return await e.client.post("/api/consent", data=json.dumps({"yes": True} if body is None else body),
                               headers={**tma(uid, e.now.t), "Content-Type": "application/json"})


# --- the signature ---

@pytest.mark.parametrize("headers", [{}, {"Authorization": "tma garbage"}, tma(STRANGER, token="999:other"),
                                     tma(STRANGER, at=START - 3601)])
@pytest.mark.parametrize("path", ["/api/status", "/api/consent"])
async def test_a_forged_or_expired_init_data_is_401(app, headers, path):
    if path == "/api/status":
        resp = await app.client.get(path, headers=headers)
    else:
        resp = await app.client.post(path, data='{"yes": true}',
                                     headers={**headers, "Content-Type": "application/json"})
    assert resp.status == 401


# --- the status ---

async def test_each_status_and_only_its_own_fields(app):
    assert await status(app, UID2) == (200, {"status": "pending", "owner": ta.NAME})
    code, got = await status(app, UID3)
    assert (code, set(got)) == (200, {"status", "terms", "consent_full"}) and got["status"] == "let_in"
    assert got["consent_full"] == ta.said(acc.CONSENT_FULL)
    # the terms in parts; glued as the chat glues them they are CONSENT word for word
    t = got["terms"]
    assert set(t) == {"intro", "head", "points", "tail"} and len(t["points"]) == 6
    assert f'{t["intro"]}\n{ta.NAME} пустил тебя. {t["head"]}:\n' + "\n".join(t["points"]) + f'\n\n{t["tail"]}' \
        == ta.said(acc.CONSENT)
    assert await status(app, UID) == (200, {"status": "in"})
    assert await status(app, OWNER) == (200, {"status": "in"})
    assert await status(app, STRANGER) == (200, {"status": "none"})


async def test_no_owner_name_is_the_word_for_him(app):
    await app.ctx.kv.set("owner_name", "")
    assert await status(app, UID2) == (200, {"status": "pending", "owner": acc.OWNER_WORD})


async def test_a_rejection_a_ban_and_a_revocation_look_like_no_request(app):
    await ta.say(app, 5550005, "/start", name="Злой", username="evil")
    await ta.press(app, OWNER, "acc:ban:5550005")
    await app.access.revoke(UID, wipe=False)
    for uid in (UID4, 5550005, UID, STRANGER):
        assert await status(app, uid) == (200, {"status": "none"})


async def test_no_room_for_a_request_is_closed_for_whoever_could_not_ask(app):
    for uid in range(5550010, 5550010 + acc.OPEN_MAX):
        await ta.say(app, uid, "/start", name="Ещё", username=None)
    assert sum(u.status == "pending" for u in app.access.users.values()) >= acc.OPEN_MAX
    assert await status(app, STRANGER) == (200, {"status": "closed"})
    assert await status(app, UID4) == (200, {"status": "closed"})  # rejected: the same as a stranger
    assert (await status(app, UID2))[1]["status"] == "pending"
    assert (await status(app, UID))[1]["status"] == "in"


async def test_an_access_table_that_did_not_load_is_closed(app):
    app.access.loaded = False
    assert await status(app, UID2) == (200, {"status": "closed"})
    assert await status(app, OWNER) == (200, {"status": "in"})


async def test_no_access_table_at_all_is_closed(app):
    app.ctx.access = None
    assert await status(app, UID2) == (200, {"status": "closed"})
    assert (await consent(app, UID3)).status == 403


async def test_the_status_opens_no_base_and_builds_no_context(app, monkeypatch):
    from planner.db import Database

    def boom(*_a, **_k):
        raise AssertionError("the status path opened something")

    before = {c.owner.id for c in app.ctx.tenants.contexts()}
    monkeypatch.setattr(Database, "connect", boom)
    monkeypatch.setattr(app.ctx.tenants, "person", boom)
    monkeypatch.setattr(app.ctx.tenants, "add", boom)
    monkeypatch.setattr(app.access, "open_tenant", boom)
    for uid in (UID, UID2, UID3, UID4, STRANGER):
        assert (await status(app, uid))[0] == 200
    assert {c.owner.id for c in app.ctx.tenants.contexts()} == before


# --- the allowlist ---

def _api_routes(app) -> set[tuple[str, str]]:
    found = set()
    for route in build_app(app.ctx).router.routes():
        path = route.resource.canonical if route.resource is not None else ""
        if path.startswith("/api/") and route.method != "HEAD":
            found.add((route.method, path))
    return found


async def test_only_status_and_consent_pass_without_a_context(app):
    routes = _api_routes(app)
    assert server.STRANGER_ROUTES == {("GET", "/api/status"), ("POST", "/api/consent")}
    assert server.STRANGER_ROUTES <= routes
    for method, path in sorted(routes - server.STRANGER_ROUTES):
        for uid in (STRANGER, UID2, UID3, UID4):
            app.now.t += 2
            resp = await app.client.request(method, path, data="{}",
                                            headers={**tma(uid, app.now.t), "Content-Type": "application/json"})
            assert resp.status == 403, (method, path, uid)


# --- consent ---

async def test_consent_from_let_in_is_the_chats_button(app, monkeypatch):
    calls = []
    real = app.access.outsider_button

    async def spy(uid, data, msg_id):
        calls.append((uid, data, msg_id))
        await real(uid, data, msg_id)

    monkeypatch.setattr(app.access, "outsider_button", spy)
    resp = await consent(app, UID3)
    assert resp.status == 200 and await resp.json() == {"status": "in"}
    assert calls == [(UID3, "acc:yes", None)]
    user = app.access.users[UID3]
    assert user.active and user.consent_at is not None
    assert app.ctx.tenants.get(UID3) is not None
    assert any("согласился и начал" in (m.text or "") for m in ta.to(app, CHAT))
    assert (await status(app, UID3))[1] == {"status": "in"}


async def test_consent_leaves_the_same_state_as_the_chat_button(app):
    """UID3 agrees in the app, a twin with the chat's button: the same row, a context each. The texts differ on
    purpose — the app's opens the setup (the welcome, «Настроить утро» once there is an address), the chat's has none
    (the welcome with the summary of the defaults); one message each."""
    twin = 5550006
    await ta.say(app, twin, "/start", name="Третий", username="third")
    await ta.press(app, OWNER, f"acc:ok:{twin}")
    before = {uid: len(ta.texts(app, uid)) for uid in (UID3, twin)}
    await ta.press(app, twin, "acc:yes")
    assert (await consent(app, UID3)).status == 200
    a, b = app.access.users[UID3], app.access.users[twin]
    assert (a.status, a.active, a.revoked_at) == (b.status, b.active, b.revoked_at) == ("approved", True, None)
    assert app.ctx.tenants.get(UID3) is not None and app.ctx.tenants.get(twin) is not None
    (in_app,), (in_chat,) = ta.texts(app, UID3)[before[UID3]:], ta.texts(app, twin)[before[twin]:]
    assert in_app == decisions.WELCOME.replace("{time}", "10:00")
    assert in_chat.startswith("Готово, это твой планер.\nНастроил: имя Третий · утро в 10:00.\n")


async def test_consent_in_the_app_marks_the_chats_consent_message(app):
    """The consent's id is kept when it is sent, so «Согласен» in the app edits it to «✅ согласен» as the
    chat's own button does; agreed, the id is forgotten."""
    twin = 5550007
    ids = record_ids(app)
    await ta.say(app, twin, "/start", name="Седьмой", username="seventh")
    await ta.press(app, OWNER, f"acc:ok:{twin}")
    sent = sent_id(app, ids, ta.said(acc.LET_IN_NO_APP), twin)
    assert await app.access.repo.request_line(twin) == sent
    assert (await consent(app, twin)).status == 200
    (edit,) = [m for m in app.session.named("EditMessageText") if m.chat_id == twin]
    assert (edit.message_id, edit.text, edit.reply_markup) == (sent, ta.said(acc.AGREED), None)
    assert await app.access.repo.request_line(twin) is None
    again = await consent(app, twin)  # a second tap: nothing new
    assert again.status == 200 and len([m for m in app.session.named("EditMessageText") if m.chat_id == twin]) == 1


async def test_a_repeat_consent_does_nothing(app):
    assert (await consent(app, UID3)).status == 200
    sent = len(app.session.sends())
    agreed = app.access.users[UID3].consent_at
    again = await consent(app, UID3)
    assert again.status == 200 and await again.json() == {"status": "in"}
    assert len(app.session.sends()) == sent and app.access.users[UID3].consent_at == agreed


@pytest.mark.parametrize("uid", [UID2, UID4, STRANGER])
async def test_consent_from_pending_or_none_is_403(app, uid):
    before = app.access.users.get(uid)
    sent = len(app.session.sends())
    assert (await consent(app, uid)).status == 403
    assert app.access.users.get(uid) == before and len(app.session.sends()) == sent
    assert STRANGER not in app.access.users  # no request is ever made from the app


@pytest.mark.parametrize("body", [{"yes": 1}, {"yes": "true"}, {"yes": False}, {}, [], {"yes": True, "x": 1}])
async def test_consent_needs_exactly_yes_true(app, body):
    assert (await consent(app, UID3, body)).status == 400
    assert app.access.users[UID3].consent_at is None and app.ctx.tenants.get(UID3) is None


# --- the limits ---

async def test_two_calls_within_two_seconds_are_429(app):
    assert (await status(app, UID2))[0] == 200
    assert (await status(app, UID2, step=1.0))[0] == 429
    assert (await status(app, UID, step=0.0))[0] == 200  # another person has his own count
    assert (await status(app, UID2, step=1.0))[0] == 200


async def test_the_31st_call_in_an_hour_is_429(app):
    for _ in range(30):
        assert (await status(app, UID2))[0] == 200
    assert (await status(app, UID2))[0] == 429
    assert (await consent(app, UID2)).status == 429  # the same count for both
    app.now.t += 3600
    assert (await status(app, UID2))[0] == 200


async def test_the_whole_path_takes_60_a_minute(app):
    for n in range(60):
        assert (await status(app, 6000000 + n, step=0.1))[0] == 200
    assert (await status(app, 6000100, step=0.1))[0] == 429
    app.now.t += 60
    assert (await status(app, 6000100))[0] == 200


async def test_a_forged_call_takes_nothing_from_the_limits(app):
    for _ in range(100):
        assert (await app.client.get("/api/status", headers={"Authorization": "tma garbage"})).status == 401
    assert (await status(app, UID2))[0] == 200


async def test_the_spoofable_headers_change_nothing(app):
    assert (await status(app, UID2))[0] == 200
    app.now.t += 1
    resp = await app.client.get("/api/status", headers={**tma(UID2, app.now.t), "X-Forwarded-For": "1.2.3.4",
                                                        "CF-Connecting-IP": "5.6.7.8"})
    assert resp.status == 429


def test_the_limit_state_is_bounded():
    limits = server.Limits(max_people=50)
    for n in range(10_000):
        limits.allow(n, START + n * 0.01)
    assert len(limits.people) <= 50 and len(limits.path) <= limits.per_minute
