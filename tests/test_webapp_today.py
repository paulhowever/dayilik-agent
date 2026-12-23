"""GET /api/today: the nearest deed and the rest of today, counted as /day counts
them (services/days); a guest's is his own, undated deeds never, not even as a count."""

from __future__ import annotations

import json
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer

from planner.models import Item, ItemStatus, ItemType
from planner.services import days
from planner.tenants import Tenants
from planner.webapp.server import build_app
from tests.fakes import OWNER, make_env
from tests.test_tenants import tenant_of
from tests.test_webapp_api import UID, NOW, feature_settings, row, tma  # noqa: F401 - the module fixture

MSK = ZoneInfo("Europe/Moscow")
TODAY = date(2026, 10, 16)


def at(day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute, tzinfo=MSK)


@pytest.fixture
async def web(db, clock, tmp_path):
    clock.set(at(16, 11))
    e = await make_env(db, clock, data_dir=str(tmp_path), features=[])
    e.ctx.tenants = Tenants(e.ctx)
    guest = await tenant_of(e.ctx, tmp_path, user_id=UID)
    guest.access = SimpleNamespace(users={UID: row(UID)})  # type: ignore[assignment] - the access table's rows
    e.ctx.tenants.add(guest)
    client = TestClient(TestServer(build_app(e.ctx, now=lambda: NOW)))
    await client.start_server()
    try:
        yield SimpleNamespace(client=client, ctx=e.ctx, clock=clock, guest=guest)
    finally:
        await client.close()
        await guest.db.close()


async def add(ctx, title: str, start: datetime | None, *, topic: str = "summary", all_day: bool = False,
              kind: ItemType = ItemType.TASK) -> None:
    await ctx.items.insert(Item(type=kind, title=title, topic=topic, status=ItemStatus.ACTIVE, start_at=start,
                                all_day=all_day))


async def today(web, uid: int = OWNER) -> dict:
    resp = await web.client.get("/api/today", headers=tma(uid))
    assert resp.status == 200
    return await resp.json()


async def test_at_eleven_the_deed_at_three_is_the_nearest_and_a_past_one_is_not(web):
    await add(web.ctx, "созвон", at(16, 9))
    await add(web.ctx, "отчёт", at(16, 15), topic="work")
    await add(web.ctx, "пары", at(16, 18, 30), topic="itmo")
    await add(web.ctx, "купить воду", at(16), all_day=True)
    await add(web.ctx, "завтра", at(17, 10))
    await add(web.ctx, "Арсенал — Спартак", at(16, 19), topic="sport", kind=ItemType.EVENT)  # a match: not /day's
    got = await today(web)
    assert got["day"] == TODAY.isoformat()
    assert got["next"] == {"time": "15:00", "title": "отчёт", "kind": "Работа"}
    assert got["rest"] == [  # timed first (the past ones marked), then all-day
        {"time": "09:00", "title": "созвон", "kind": None, "past": True},
        {"time": "18:30", "title": "пары", "kind": "Учёба", "past": False},
        {"time": None, "title": "купить воду", "kind": None, "past": False}]
    assert got["read_at"].startswith("2026-10-16T11:00")
    assert got["label"] == "пт, 16 окт"  # the card's date is text/dates', not a month list of the page's own


async def test_the_count_matches_day(web):
    for hour in (8, 12, 21):
        await add(web.ctx, f"дело {hour}", at(16, hour))
    await add(web.ctx, "весь день", at(16), all_day=True)
    got = await today(web)
    assert 1 + len(got["rest"]) == len(await days.day_lines(web.ctx, TODAY)) == 4


async def test_a_deed_due_this_minute_is_still_the_nearest(web):
    await add(web.ctx, "сейчас", at(16, 11))
    assert (await today(web))["next"]["title"] == "сейчас"


async def test_undated_deeds_never_appear_not_even_as_a_count(web):
    await add(web.ctx, "секретное без даты", None)
    await add(web.ctx, "дело", at(16, 15))
    got = await today(web)
    assert "секретное" not in json.dumps(got, ensure_ascii=False)
    assert got["rest"] == [] and got["overdue"] == 0


async def test_an_empty_day_is_an_empty_answer(web):
    got = await today(web)
    assert (got["next"], got["rest"], got["overdue"]) == (None, [], 0)


async def test_after_the_last_deed_next_is_null_and_the_day_stays_in_rest(web):
    await add(web.ctx, "утро", at(16, 9))
    web.clock.set(at(16, 22))
    got = await today(web)
    assert got["next"] is None
    assert got["rest"] == [{"time": "09:00", "title": "утро", "kind": None, "past": True}]


async def test_overdue_is_a_count_of_dated_work_before_today(web):
    await add(web.ctx, "вчерашний отчёт", at(15, 18))
    await add(web.ctx, "дедлайн", at(10, 12), kind=ItemType.DEADLINE)
    await add(web.ctx, "вчерашний концерт", at(15, 19), kind=ItemType.EVENT)  # an event passes, it is not owed
    await add(web.ctx, "без даты", None)
    got = await today(web)
    assert got["overdue"] == 2
    assert "вчерашний" not in json.dumps(got["rest"], ensure_ascii=False)


async def test_late_lists_what_is_overdue_oldest_first(web):
    """The card's «просрочено» opens to its deeds: the day, the time, the title — what the summary marks ⚠️."""
    await add(web.ctx, "вчерашний отчёт", at(15, 18), topic="work")
    await add(web.ctx, "дедлайн", at(10), kind=ItemType.DEADLINE, all_day=True, topic="itmo")
    await add(web.ctx, "вчерашний концерт", at(15, 19), kind=ItemType.EVENT)
    got = await today(web)
    assert got["late"] == [
        {"day": "сб, 10 окт", "time": None, "title": "дедлайн", "kind": "Учёба"},
        {"day": "чт, 15 окт", "time": "18:00", "title": "вчерашний отчёт", "kind": "Работа"}]
    assert got["overdue"] == len(got["late"])


async def test_twins_of_one_overdue_deed_are_one_line(web):
    """One deed recorded twice (his message and the site) is one overdue line, as the board shows it once."""
    await add(web.ctx, "занести справку", at(14), all_day=True)
    await add(web.ctx, "справка - занести", at(14), all_day=True)
    got = await today(web)
    assert got["overdue"] == 1 and len(got["late"]) == 1


async def test_post_is_the_link_to_the_summary_s_plan_message(web):
    """«Весь план — в summary» opens the board's message; the key is the board's own (the core imports no
    feature, so the test holds the two names together)."""
    from planner.features.board.service import STATE
    from planner.webapp.server import PLAN_POST

    assert PLAN_POST == STATE
    assert (await today(web))["post"] is None  # no board yet: no line on the card
    await web.ctx.kv.set(STATE, {"itmo": {"id": 5, "thread": 3, "hash": "x"},
                                 "summary": {"id": 77, "thread": 9, "hash": "y"}})
    assert (await today(web))["post"] == "https://t.me/c/1234567890/9/77"
    web.ctx.tg.chat_id = OWNER  # a private chat: t.me/c opens nothing there
    assert (await today(web))["post"] is None


@pytest.mark.parametrize("state", [
    "сломано", ["summary"], {"summary": "77"}, {"summary": {"thread": 9}}, {"summary": {"id": "abc"}},
    {"summary": {"id": 77, "thread": "x"}}, {"summary": {"id": None}}])
async def test_a_broken_board_state_is_no_line_not_a_500(web, state):
    """The board's key is another feature's; whatever lies there, the card opens, without the plan's line."""
    from planner.webapp.server import PLAN_POST

    await web.ctx.kv.set(PLAN_POST, state)
    assert (await today(web))["post"] is None


async def test_a_guest_gets_his_own_day_only(web):
    """The guest's card is the same answer from his own context: his deeds, never the owner's, no plan link."""
    from planner.webapp.server import PLAN_POST

    await add(web.guest, "его дело", at(16, 15))
    await add(web.ctx, "дело владельца", at(16, 14))
    await add(web.ctx, "ранее у владельца", at(15, 10))  # the owner's overdue is not the guest's
    await web.ctx.kv.set(PLAN_POST, {"summary": {"id": 77, "thread": 9, "hash": "y"}})  # the owner's board, not his
    got = await today(web, UID)
    assert got["next"]["title"] == "его дело" and got["rest"] == [] and got["overdue"] == 0
    assert got["post"] is None
    assert "владельца" not in json.dumps(got, ensure_ascii=False)
    assert (await today(web))["next"]["title"] == "дело владельца"  # and the other way round


async def test_a_guest_s_group_classes_are_in_his_card_as_in_his_day(web):
    """The study layer's lines come through ctx.day_sections (his /day lists them); the card counts them too,
    ordered by time with his own deeds, the past ones marked. The owner's answer is not changed by them."""
    async def classes(_ctx, _day):  # the shape of features/study's day_section: HTML lines, a time span first
        return ["<code>10:00–11:30</code> статистика · ауд. 1234", "<code>13:30–15:00</code> "
                '<a href="https://example.org/x">физра</a>', "📌 лаба 3 · до сб, 24 окт"]

    web.guest.day_sections.append(classes)
    await add(web.guest, "его дело", at(16, 23, 59))
    got = await today(web, UID)
    assert got["next"] == {"time": "13:30", "title": "физра", "kind": None}
    assert got["rest"] == [{"time": "10:00", "title": "статистика · ауд. 1234", "kind": None, "past": True},
                           {"time": "23:59", "title": "его дело", "kind": None, "past": False},
                           {"time": None, "title": "лаба 3 · до сб, 24 окт", "kind": None, "past": False}]
    assert "статистика" not in json.dumps(await today(web), ensure_ascii=False)


async def test_a_guest_s_undated_deed_is_not_in_his_day(web):
    await add(web.guest, "без даты у гостя", None)
    got = await today(web, UID)
    assert (got["next"], got["rest"]) == (None, [])


async def test_a_forged_signature_is_401(web):
    resp = await web.client.get("/api/today", headers=tma(OWNER, token="999:other"))
    assert resp.status == 401
