"""A person's calendar feed (cal/feed.py): his dated items at a secret address, read by his phone's
calendar. The token is the only lock, so: whose feed comes only from the bases, off means gone, and a guest never
gets anyone else's events."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from icalendar import Calendar

from planner.cal import feed
from planner.models import Item, ItemStatus, ItemType
from planner.tenants import Tenants
from planner.webapp import server
from planner.webapp.server import build_app
from tests.conftest import MSK
from tests.fakes import make_env
from tests.test_tenants import tenant_of
from tests.test_webapp_api import UID, NOW, row

BASE = "https://bot.example"
DAY = datetime(2026, 10, 20, 10, 0, tzinfo=MSK)


def item(title: str, *, start: datetime | None = DAY, kind: ItemType = ItemType.EVENT,
         status: ItemStatus = ItemStatus.ACTIVE, all_day: bool = False, **meta) -> Item:
    return Item(type=kind, title=title, status=status, start_at=start, all_day=all_day, meta=dict(meta),
                topic="summary")


def titles(text: str) -> set[str]:
    return {str(ev.get("summary")) for ev in Calendar.from_ical(text).walk("VEVENT")}


def test_the_feed_is_what_icloud_would_get_minus_the_long_past():
    now = DAY
    items = [
        item("встреча"),
        item("лаба", kind=ItemType.DEADLINE, all_day=True),
        item("сделано", status=ItemStatus.DONE),
        item("заметка", kind=ItemType.NOTE),
        item("снято", status=ItemStatus.DROPPED),
        item("предложено", status=ItemStatus.PROPOSED),
        item("без даты", start=None, kind=ItemType.TASK),
        item("давно", start=now - timedelta(days=90)),
        item("серия", start=now - timedelta(days=200), rrule="FREQ=WEEKLY"),
        item("не в календарь", no_calendar=True),
    ]
    assert titles(feed.build_feed(items, now=now)) == {"встреча", "лаба", "✓ сделано", "серия"}


def test_the_feed_names_itself_and_keeps_no_links_into_his_chats():
    it = item("встреча", description="аудитория 3")
    it.source_chat_id, it.source_msg_id = -100123, 7
    cal = Calendar.from_ical(feed.build_feed([it], now=DAY))
    assert str(cal.get("x-wr-calname")) == feed.NAME
    (ev,) = cal.walk("VEVENT")
    assert str(ev.get("description")) == "аудитория 3"


def test_the_feed_keeps_the_newest_when_there_are_too_many():
    many = [item(f"д{n}", start=DAY + timedelta(hours=n)) for n in range(feed.MAX_EVENTS + 5)]
    kept = feed.kept(many, DAY)
    assert len(kept) == feed.MAX_EVENTS and kept[-1].title == f"д{feed.MAX_EVENTS + 4}"


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.tenants = Tenants(e.ctx)
    guest = await tenant_of(e.ctx, tmp_path, user_id=UID)
    guest.access = SimpleNamespace(users={UID: row(UID)})  # type: ignore[assignment]
    e.ctx.tenants.add(guest)
    clock = {"now": NOW}
    client = TestClient(TestServer(build_app(e.ctx, now=lambda: clock["now"])))
    await client.start_server()

    async def get(path: str, *, after: float = 60.0):
        clock["now"] += after  # a calendar app's next poll, past the rescan and the gap
        return await client.get(path)

    try:
        yield SimpleNamespace(client=client, ctx=e.ctx, guest=guest, get=get)
    finally:
        await client.close()
        await guest.db.close()


def token(text: str) -> str:
    url = next(word for word in text.split() if word.startswith(BASE))
    return url.removeprefix(f"{BASE}/cal/").removesuffix(".ics")


async def test_his_link_opens_his_events_and_nobody_elses(env):
    await env.guest.items.insert(item("его пара"))
    await env.ctx.items.insert(item("дело владельца"))
    mine = token(await feed.answer(env.guest, "", base=BASE, private=True))
    resp = await env.get(f"/cal/{mine}.ics")
    assert resp.status == 200 and resp.content_type == "text/calendar"
    assert titles(await resp.text()) == {"его пара"}
    owners = token(await feed.answer(env.ctx, "", base=BASE, private=True))
    assert titles(await (await env.get(f"/cal/{owners}.ics")).text()) == {"дело владельца"}


async def test_the_link_stays_until_he_asks_for_a_new_one(env):
    first = token(await feed.answer(env.guest, "", base=BASE, private=True))
    assert token(await feed.answer(env.guest, "", base=BASE, private=True)) == first
    second = token(await feed.answer(env.guest, "new", base=BASE, private=True))
    assert second != first
    assert (await env.get(f"/cal/{first}.ics")).status == 404
    assert (await env.get(f"/cal/{second}.ics")).status == 200


async def test_off_closes_the_address(env):
    mine = token(await feed.answer(env.guest, "", base=BASE, private=True))
    assert await feed.answer(env.guest, "off", base=BASE, private=True) == feed.TURNED_OFF
    assert (await env.get(f"/cal/{mine}.ics")).status == 404
    assert await feed.answer(env.guest, "выкл", base=BASE, private=True) == feed.WAS_OFF


async def test_a_revoked_guests_link_is_dead(env):
    mine = token(await feed.answer(env.guest, "", base=BASE, private=True))
    env.guest.access.users[UID].revoked_at = "2026-11-02T10:00:00"
    assert (await env.get(f"/cal/{mine}.ics")).status == 404


async def test_no_link_without_a_permanent_address_or_outside_his_private_chat(env):
    assert await feed.answer(env.guest, "", base="", private=True) == feed.NO_ADDRESS
    assert await feed.answer(env.guest, "", base=BASE, private=False) == feed.ONLY_PRIVATE
    assert await feed.token_of(env.guest) is None  # neither made a token


async def test_unknown_and_malformed_tokens_are_not_found(env):
    assert (await env.get(f"/cal/{'a' * 32}.ics")).status == 404
    assert (await env.get("/cal/short.ics")).status == 404


async def test_guesses_read_the_bases_at_most_once_per_rescan(env, monkeypatch):
    reads = []
    real = feed.token_of

    async def counted(ctx):
        reads.append(ctx.owner.id)
        return await real(ctx)

    monkeypatch.setattr(feed, "token_of", counted)
    for _ in range(5):
        assert (await env.get(f"/cal/{'b' * 32}.ics", after=1.0)).status == 404
    assert len(reads) == 2  # one scan of the owner and the guest, then nothing for the other four guesses


async def test_a_new_link_works_after_the_next_scan_and_one_feed_is_built_at_most_every_gap(env):
    assert (await env.get(f"/cal/{'b' * 32}.ics")).status == 404  # a scan, before he has a link
    mine = token(await feed.answer(env.guest, "", base=BASE, private=True))
    assert (await env.get(f"/cal/{mine}.ics", after=1.0)).status == 404  # not in the index yet
    assert (await env.get(f"/cal/{mine}.ics", after=server.FEED_RESCAN)).status == 200
    assert (await env.get(f"/cal/{mine}.ics", after=1.0)).status == 429
    assert (await env.get(f"/cal/{mine}.ics", after=server.FEED_GAP)).status == 200


def test_a_broken_item_is_left_out_not_the_whole_feed():
    broken = [item("плохая серия", rrule="FREQ=WEEKLY;UNTIL=bad"), item("плохой пропуск", rrule="FREQ=DAILY",
              skip=["bad"]), item("плохой будильник", alarms=["junk"]), item("встреча")]
    assert titles(feed.build_feed(broken, now=DAY)) == {"встреча"}


def test_over_the_cap_the_series_stay_and_the_oldest_singles_go(monkeypatch):
    monkeypatch.setattr(feed, "MAX_EVENTS", 3)
    singles = [item(f"д{n}", start=DAY + timedelta(hours=n)) for n in range(4)]
    series = item("серия", start=DAY - timedelta(days=300), rrule="FREQ=WEEKLY")
    assert [i.title for i in feed.kept([series, *singles], DAY)] == ["серия", "д2", "д3"]


def test_the_token_key_is_masked_in_a_ticket():
    from planner.services.tickets import SECRET_KEY

    assert SECRET_KEY.search(feed.TOKEN.removeprefix("state:"))
