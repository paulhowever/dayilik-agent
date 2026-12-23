"""iCloud calendar sync: backoff, stale write-backs, skipped no-op pushes and the CalDAV client on a stub."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from planner.cal import CalendarSync, FakeCalendar
from planner.cal import client as cal_client
from planner.cal import sync as cal_sync
from planner.cal.sync import MAX_ATTEMPTS, retry_delay
from planner.models import Item, ItemStatus, ItemType
from planner.repo import ItemsRepo
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")


def _event(**kw):
    base = dict(type=ItemType.EVENT, title="пара", status=ItemStatus.ACTIVE, topic="itmo",
                start_at=datetime(2026, 10, 21, 10, 0, tzinfo=MSK), end_at=datetime(2026, 10, 21, 11, 30, tzinfo=MSK))
    base.update(kw)
    return Item(**base)


async def _setup(db, clock, port=None):
    items = ItemsRepo(db, clock)
    cal = port or FakeCalendar()
    return items, cal, CalendarSync(cal, items, clock)


# --- backoff ----------------------------------------------------------------------------------------------------

def test_retry_delay_doubles_from_5_minutes_up_to_6_hours():
    assert [retry_delay(n) for n in (1, 2, 3)] == [timedelta(minutes=5), timedelta(minutes=10), timedelta(minutes=20)]
    assert retry_delay(9) == timedelta(hours=6)


async def test_failed_push_waits_for_its_backoff(db, clock):
    items, cal, sync = await _setup(db, clock)
    cal.fail = True
    item = await sync.reconcile(await items.insert(_event()))
    assert item.meta["calendar_pending"] and item.meta["calendar_attempts"] == 1
    cal.fail = False
    cal.calls.clear()
    assert await sync.retry_pending() == 0 and cal.calls == []  # 5 minutes have not passed
    clock.set(clock.now() + timedelta(minutes=5))
    assert await sync.retry_pending() == 1
    stored = await items.get(item.id)
    assert not any(k in stored.meta for k in ("calendar_pending", "calendar_attempts", "calendar_retry_at"))
    assert stored.calendar_uid in cal.events


async def test_retry_stops_at_the_first_failure(db, clock):
    items, cal, sync = await _setup(db, clock)
    cal.fail = True
    for title in ("a", "b", "c"):
        await sync.reconcile(await items.insert(_event(title=title)))
    clock.set(clock.now() + timedelta(hours=1))
    cal.calls.clear()
    assert await sync.retry_pending() == 0
    assert len(cal.calls) == 1  # iCloud is down: one call per run, not one per item
    attempts = sorted([int((await items.get(i)).meta["calendar_attempts"]) for i in await items.calendar_pending_ids()])
    assert attempts == [1, 1, 2]


async def test_after_max_attempts_the_item_is_failed_and_not_retried(db, clock):
    items, cal, sync = await _setup(db, clock)
    cal.fail = True
    item = await items.insert(_event())
    await sync.reconcile(item)
    for _ in range(MAX_ATTEMPTS):
        clock.set(clock.now() + timedelta(hours=7))
        await sync.retry_pending()
    stored = await items.get(item.id)
    assert stored.meta.get("calendar_failed") and "calendar_pending" not in stored.meta
    assert await items.calendar_pending_ids() == [] and await items.calendar_failed_count() == 1
    cal.fail = False  # the next edit tries again and clears the mark
    stored = await sync.reconcile(await items.update(stored.copy(title="пара 2")))
    assert "calendar_failed" not in stored.meta and stored.calendar_uid in cal.events
    assert await items.calendar_failed_count() == 0


async def test_an_item_that_cannot_be_an_event_fails_at_once(db, clock, monkeypatch):
    items, cal, sync = await _setup(db, clock)

    def broken(*_a, **_kw):
        raise ValueError("bad rrule")

    monkeypatch.setattr(cal_sync, "build_ics", broken)
    stored = await sync.reconcile(await items.insert(_event()))
    assert stored.meta.get("calendar_failed") and not stored.meta.get("calendar_pending")
    assert stored.calendar_uid is None and cal.calls == []


async def test_help_counts_failed_items(db, clock):
    from planner.bot.handlers_core import calendar_help

    env = await make_env(db, clock)
    (hint,) = await calendar_help(env.ctx)
    assert "Занятость" in hint and "Публичный календарь" in hint
    await env.ctx.kv.set("busy_calendar", False)
    assert await calendar_help(env.ctx) == []
    item = await env.ctx.items.insert(_event(meta={"calendar_failed": True}))
    assert item.id is not None
    (line,) = await calendar_help(env.ctx)
    assert "1 пункт" in line


# --- no-op pushes and stale write-backs ---------------------------------------------------------------------------

async def test_unchanged_event_is_not_pushed_again(db, clock):
    items, cal, sync = await _setup(db, clock)
    item = await sync.reconcile(await items.insert(_event()))
    assert cal.calls == [("put", item.calendar_uid)]
    clock.set(clock.now() + timedelta(hours=1))  # a new dtstamp alone is no change
    item = await sync.reconcile(await items.update(item.copy(meta={**item.meta, "teacher": "Иванов"})))
    assert len(cal.calls) == 1
    await sync.reconcile(await items.update(item.copy(title="лекция")))
    assert len(cal.calls) == 2 and "SUMMARY:лекция" in cal.events[item.calendar_uid]


class EditDuringPut(FakeCalendar):
    """The owner's edit lands while the PUT is in flight."""

    def __init__(self, items: ItemsRepo) -> None:
        super().__init__()
        self.items = items
        self.edit = True

    async def put(self, uid, ics, calendar=None):
        await super().put(uid, ics, calendar)
        if self.edit:
            self.edit = False
            item = (await self.items.query())[0]
            await self.items.update(item.copy(title="перенесли", meta={**item.meta, "description": "новое"}))


async def test_an_edit_during_the_push_is_kept_and_pushed_again(db, clock):
    items = ItemsRepo(db, clock)
    port = EditDuringPut(items)
    sync = CalendarSync(port, items, clock)
    item = await sync.reconcile(await items.insert(_event()))
    stored = await items.get(item.id)
    assert stored.title == "перенесли" and stored.meta["description"] == "новое"  # the edit is not overwritten
    assert stored.meta.get("calendar_pending") and "calendar_hash" not in stored.meta
    assert stored.calendar_uid in port.events  # the uid of the event that did land is kept
    assert await sync.retry_pending() == 1
    assert "SUMMARY:перенесли" in port.events[stored.calendar_uid]


async def test_undo_pushes_the_restored_state(db, clock):
    env = await make_env(db, clock)
    (item,) = await env.ctx.actions.propose([_event()])
    item = await env.ctx.actions.accept(item.id)
    await env.ctx.actions.update(item.id, start_at=datetime(2026, 10, 22, 10, 0, tzinfo=MSK),
                                 end_at=datetime(2026, 10, 22, 11, 0, tzinfo=MSK))
    assert "20261022T100000" in env.cal.events[item.calendar_uid]
    await env.ctx.actions.undo()
    assert "20261021T100000" in env.cal.events[item.calendar_uid]  # an old digest would have skipped this


# --- CalDAV client on a stub principal ----------------------------------------------------------------------------

class StubCal:
    def __init__(self, name):
        self.name = name

    def get_display_name(self):
        return self.name


class StubPrincipal:
    def __init__(self):
        self.made: list[str] = []
        self.listed = 0

    def calendars(self):
        self.listed += 1
        return [StubCal("Planner"), StubCal("Пары")]

    def make_calendar(self, name):
        self.made.append(name)
        return StubCal(name)


class StubEvent:
    def __init__(self, outcomes):
        self.outcomes = outcomes

    def save(self):
        exc = self.outcomes.pop(0) if self.outcomes else None
        if exc is not None:
            raise exc

    def delete(self):
        self.save()


@pytest.fixture
def stub_dav(monkeypatch):
    import caldav

    seen: dict = {}
    principal = StubPrincipal()

    class Client:
        def __init__(self, **kw):
            seen.update(kw)
            self.session = SimpleNamespace(close=lambda: None)

        def principal(self):
            return principal

    monkeypatch.setattr(caldav, "DAVClient", Client)
    outcomes: list = []
    monkeypatch.setattr(cal_client.CalDAVCalendar, "_event_at", staticmethod(lambda cal, uid, data=None:
                                                                              StubEvent(outcomes)))
    return seen, principal, outcomes


def test_caldav_talks_to_icloud_without_http3():
    # caldav 3 goes through niquests, which tries HTTP/3 (QUIC over UDP) with iCloud; where large datagrams do not
    # pass, they fail with OSError 90 «Message too long» and a call dies with ConnectionError. TCP works.
    client = cal_client.CalDAVCalendar("https://caldav.example", "u", "p", "Planner", "Europe/Moscow")._dav_client()
    assert client.session._disable_http3 is True


async def test_caldav_client_has_a_timeout(stub_dav):
    seen, principal, _ = stub_dav
    cal = cal_client.CalDAVCalendar("https://caldav.example", "u", "p", "Planner", "Europe/Moscow")
    await cal.put("x@planner-bot", "ICS")
    assert seen["timeout"] == cal_client.TIMEOUT and principal.made == []
    await cal.put("y@planner-bot", "ICS", "Занятость")
    assert principal.made == ["Занятость"]  # a missing calendar is created once


async def test_a_delete_never_creates_a_missing_calendar(stub_dav):
    _, principal, _ = stub_dav
    cal = cal_client.CalDAVCalendar("https://caldav.example", "u", "p", "Planner", "Europe/Moscow")
    await cal.delete("x@planner-bot", "Занятость")  # deleted on the phone: nothing to delete
    assert principal.made == []


async def test_a_gone_calendar_is_looked_up_again(stub_dav):
    from caldav.lib.error import NotFoundError, PutError

    _, principal, outcomes = stub_dav
    cal = cal_client.CalDAVCalendar("https://caldav.example", "u", "p", "Planner", "Europe/Moscow")
    await cal.put("x@planner-bot", "ICS")
    assert principal.listed == 1
    outcomes.append(NotFoundError("gone"))
    with pytest.raises(NotFoundError):
        await cal.put("x@planner-bot", "ICS")
    await cal.put("x@planner-bot", "ICS")
    assert principal.listed == 2  # the cached calendar was dropped
    outcomes.append(PutError("https://caldav.example/x 410 Gone"))
    with pytest.raises(PutError):
        await cal.put("x@planner-bot", "ICS")
    await cal.put("x@planner-bot", "ICS")
    assert principal.listed == 3
    outcomes.append(ConnectionError("down"))
    with pytest.raises(ConnectionError):
        await cal.put("x@planner-bot", "ICS")
    await cal.put("x@planner-bot", "ICS")
    assert principal.listed == 3  # a network error keeps the cache


# --- «Занятость» --------------------------------------------------------------------------------------------------

def _blocks(cal):
    return {uid: ics for uid, ics in cal.events.items() if cal.calendar_of.get(uid) == "Занятость"}


async def _busy_env(db, clock):
    env = await make_env(db, clock)

    async def add(**kw):
        (item,) = await env.ctx.actions.propose([_event(**kw)])
        return await env.ctx.actions.accept(item.id)

    return env, add


async def test_classes_trainings_and_interviews_get_a_busy_block(db, clock):
    env, add = await _busy_env(db, clock)
    lesson = await add(title="Матан (лекция)", meta={"calendar": "Пары", "schedule_key": "myitmo",
                                                     "teacher": "Иванов", "link": "https://ktalk.ru/x"})
    await add(title="фокус: лабы", meta={"schedule_key": "focus", "rrule": "FREQ=WEEKLY;BYDAY=MO"})
    await add(title="тренировка", topic="gym")
    await add(title="Собес: Ромашка", topic="work", meta={"vacancy_id": 3, "description": "Повторить: SQL"})
    blocks = _blocks(env.cal)
    assert set(blocks) == {i.uid + "@planner-busy" for i in await env.ctx.items.query()}
    for ics in blocks.values():
        assert "SUMMARY:Занят" in ics and "DESCRIPTION" not in ics and "VALARM" not in ics
        assert not any(word in ics for word in ("Матан", "фокус", "тренировка", "Яндекс", "ktalk", "#"))
    assert "20261021T100000" in blocks[lesson.uid + "@planner-busy"]
    assert sum("RRULE:FREQ=WEEKLY;BYDAY=MO" in ics for ics in blocks.values()) == 1
    # the morning plan reads Planner, Спорт and Пары, never the blocks
    events = await env.cal.events_between(datetime(2026, 10, 21, tzinfo=MSK), datetime(2026, 10, 22, tzinfo=MSK))
    assert "Занят" not in [e.summary for e in events]


async def test_private_all_day_and_sport_items_get_no_block(db, clock):
    env, add = await _busy_env(db, clock)
    await add(title="юрист", topic="me")
    await add(title="созвон по работе", topic="work")
    await add(title="разобрать доки", topic="it")
    await add(title="матч", topic="sport", meta={"calendar": "Спорт"})
    await add(title="сдать лабу", type=ItemType.DEADLINE)
    await add(title="пара весь день", all_day=True)
    await add(title="подготовиться", type=ItemType.TASK)
    assert _blocks(env.cal) == {}
    assert len(env.cal.events) == 7


async def test_block_follows_moves_and_leaves_with_the_item(db, clock):
    env, add = await _busy_env(db, clock)
    item = await add()
    uid = item.uid + "@planner-busy"
    await env.ctx.actions.update(item.id, start_at=datetime(2026, 10, 23, 12, 0, tzinfo=MSK),
                                 end_at=datetime(2026, 10, 23, 13, 0, tzinfo=MSK))
    assert "20261023T120000" in env.cal.events[uid]
    await env.ctx.actions.drop(item.id)  # a hidden my.itmo lesson is dropped the same way
    assert _blocks(env.cal) == {} and "calendar_busy" not in (await env.ctx.items.get(item.id)).meta


async def test_setting_off_removes_blocks_and_on_brings_them_back(db, clock):
    env, add = await _busy_env(db, clock)
    item = await add()
    assert len(_blocks(env.cal)) == 1
    await env.ctx.kv.set("busy_calendar", False)
    assert await env.ctx.calendar.refresh_busy() == 1
    assert _blocks(env.cal) == {} and item.calendar_uid in env.cal.events  # the Planner event stays
    await add(title="ещё пара")  # nothing new while it is off
    assert _blocks(env.cal) == {}
    await env.ctx.kv.set("busy_calendar", True)
    assert await env.ctx.calendar.refresh_busy() == 2
    env.cal.calls.clear()
    assert await env.ctx.calendar.refresh_busy() == 0 and env.cal.calls == []  # nothing to do: no calls


async def test_refresh_fills_blocks_for_items_synced_before_the_feature(db, clock):
    env, _ = await _busy_env(db, clock)
    await env.ctx.kv.set("busy_calendar", False)
    (item,) = await env.ctx.actions.propose([_event()])
    await env.ctx.actions.accept(item.id)
    await env.ctx.kv.set("busy_calendar", True)
    env.cal.fail = True
    assert await env.ctx.calendar.refresh_busy() == 0  # iCloud down: nothing marked, the next hour tries again
    assert "calendar_pending" not in (await env.ctx.items.get(item.id)).meta
    env.cal.fail = False
    assert await env.ctx.calendar.refresh_busy() == 1 and len(_blocks(env.cal)) == 1


