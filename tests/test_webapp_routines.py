"""GET/POST /api/routines: the routines of the asker's own base, through the
proactive feature's ctx hook; a guest sees and changes only his own."""

from __future__ import annotations

from datetime import datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer

from planner.features.proactive import ProactiveFeature
from planner.models import ItemStatus
from planner.tenants import Tenants
from planner.webapp.server import build_app
from tests.fakes import OWNER, make_env
from tests.test_tenants import tenant_of
from tests.test_webapp_api import UID, NOW, feature_settings, post, row, tma  # noqa: F401 - the module fixture

MSK = ZoneInfo("Europe/Moscow")


@pytest.fixture
async def web(db, clock, tmp_path):
    clock.set(datetime(2026, 10, 26, 12, tzinfo=MSK))  # a Monday
    e = await make_env(db, clock, data_dir=str(tmp_path), features=[ProactiveFeature()], calendar=False)
    e.ctx.tenants = Tenants(e.ctx)
    guest = await tenant_of(e.ctx, tmp_path, user_id=UID, features=[ProactiveFeature()])
    guest.access = SimpleNamespace(users={UID: row(UID)})  # type: ignore[assignment] - the access table's rows
    e.ctx.tenants.add(guest)
    client = TestClient(TestServer(build_app(e.ctx, now=lambda: NOW)))
    await client.start_server()
    try:
        yield SimpleNamespace(client=client, ctx=e.ctx, guest=guest)
    finally:
        await client.close()
        await guest.db.close()


async def listed(web, uid: int) -> list[dict]:
    resp = await web.client.get("/api/routines", headers=tma(uid))
    assert resp.status == 200
    return (await resp.json())["routines"]


async def test_the_owner_adds_a_routine_and_sees_its_rule(web):
    resp = await post(web, "/api/routines", OWNER, {"add": "каждую сб купить воду"})
    assert resp.status == 200
    added = await resp.json()
    assert added["title"] == "купить воду" and added["rule_text"] == "сб"
    (one,) = await listed(web, OWNER)
    assert (one["id"], one["title"], one["rule_text"], one["last_done"]) == (added["id"], "купить воду", "сб", None)


async def test_text_without_a_repeat_is_400_with_the_error_and_writes_nothing(web):
    resp = await post(web, "/api/routines", OWNER, {"add": "купить воду"})
    assert resp.status == 400
    assert "повтор" in (await resp.json())["error"]
    assert await listed(web, OWNER) == []


@pytest.mark.parametrize("body", [{}, {"add": 5}, {"remove": "1", "title": "x"}, {"remove": True, "title": "x"},
                                  {"remove": 1}, [], "x"])
async def test_a_bad_body_is_400(web, body):
    assert (await post(web, "/api/routines", OWNER, body)).status == 400


async def test_remove_drops_it_and_undo_brings_it_back(web):
    added = await (await post(web, "/api/routines", OWNER, {"add": "каждую сб купить воду"})).json()
    resp = await post(web, "/api/routines", OWNER, {"remove": added["id"], "title": "купить воду"})
    assert resp.status == 200 and await resp.json() == {"removed": "купить воду"}
    assert (await web.ctx.items.get(added["id"])).status == ItemStatus.DROPPED
    assert await listed(web, OWNER) == []
    assert (await post(web, "/api/undo", OWNER, {})).status == 200
    assert [r["id"] for r in await listed(web, OWNER)] == [added["id"]]


async def test_remove_of_a_changed_list_is_409(web):
    added = await (await post(web, "/api/routines", OWNER, {"add": "каждую сб купить воду"})).json()
    resp = await post(web, "/api/routines", OWNER, {"remove": added["id"], "title": "другое"})
    assert resp.status == 409
    assert len(await listed(web, OWNER)) == 1


async def test_two_people_see_and_change_only_their_own(web):
    mine = await (await post(web, "/api/routines", OWNER, {"add": "каждую сб купить воду"})).json()
    his = await (await post(web, "/api/routines", UID, {"add": "по пн и чт разобрать почту"})).json()
    assert [r["title"] for r in await listed(web, OWNER)] == ["купить воду"]
    assert [r["title"] for r in await listed(web, UID)] == ["разобрать почту"]
    assert (await web.guest.items.get(his["id"])).title == "разобрать почту"  # written in his own base
    # his remove of the owner's id is his own base's id: not the owner's routine, never dropped there
    resp = await post(web, "/api/routines", UID, {"remove": mine["id"], "title": "купить воду"})
    assert resp.status == 409
    assert (await web.ctx.items.get(mine["id"])).status == ItemStatus.ACTIVE
    # his undo takes back his own action only
    assert (await post(web, "/api/undo", UID, {})).status == 200
    assert await listed(web, UID) == []
    assert [r["title"] for r in await listed(web, OWNER)] == ["купить воду"]


async def test_without_the_feature_it_is_404(web):
    web.ctx.routines_api = None
    assert (await web.client.get("/api/routines", headers=tma(OWNER))).status == 404
    assert (await post(web, "/api/routines", OWNER, {"add": "каждую сб купить воду"})).status == 404


async def test_routines_need_the_signed_door(web):
    assert (await web.client.get("/api/routines")).status == 401
    assert (await web.client.get("/api/routines", headers=tma(5550002))).status == 403


async def test_the_series_starts_on_its_day(web):
    added = await (await post(web, "/api/routines", OWNER, {"add": "каждую сб купить воду"})).json()
    item = await web.ctx.items.get(added["id"])
    assert item.start_at.timetz().replace(tzinfo=None) == time(0) and item.start_at.date().isoformat() == "2026-10-31"


async def test_a_twin_add_writes_nothing_so_undo_never_takes_back_the_previous_action(web):
    """A routine already there is «existing», no journal group; /api/undo then undoes the last real add,
    never drops the twin's original by taking back an unrelated earlier group."""
    await post(web, "/api/routines", OWNER, {"add": "каждую сб купить воду"})
    bread = await (await post(web, "/api/routines", OWNER, {"add": "каждую сб купить хлеб"})).json()
    assert "existing" not in bread
    resp = await post(web, "/api/routines", OWNER, {"add": "каждую сб купить хлеб"})
    assert resp.status == 200
    again = await resp.json()
    assert again == {**bread, "existing": True}
    assert [r["title"] for r in await listed(web, OWNER)] == ["купить воду", "купить хлеб"]
    assert (await post(web, "/api/undo", OWNER, {})).status == 200  # the bread's own add, the only one to take back
    assert [r["title"] for r in await listed(web, OWNER)] == ["купить воду"]
