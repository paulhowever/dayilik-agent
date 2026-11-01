import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from planner.cal import CalendarSync, FakeCalendar, build_ics
from planner.llm import (
    LLM,
    AggregateViolation,
    BudgetExceeded,
    LLMRequest,
    ProviderUnavailable,
    assert_aggregate_only,
)
from planner.models import Item, ItemStatus, ItemType
from planner.repo import ItemsRepo, UsageRepo

MSK = ZoneInfo("Europe/Moscow")


class StubProvider:
    def __init__(self, name, paid=False, result=None, fail=False):
        self.name = name
        self.paid = paid
        self.result = result or {"ok": name}
        self.fail = fail
        self.requests: list[LLMRequest] = []

    async def complete(self, req):
        self.requests.append(req)
        if self.fail:
            raise ProviderUnavailable("429")
        return self.result


def make_llm(db, clock, providers, limit=5):
    return LLM(providers={p.name: p for p in providers}, usage=UsageRepo(db), clock=clock, paid_daily_limit=limit)


# --- guard --------------------------------------------------------------------

def test_guard_accepts_aggregates():
    assert_aggregate_only({"by_hour": {"h09": 4, "h22": 7}, "weekday": "wed", "share": 0.25, "ok": True})


@pytest.mark.parametrize(
    "payload",
    [
        {"title": "лаба по вычгему"},
        {"items": ["Buy milk tomorrow"]},
        {"Лабы": 3},
        {"x": {"y": [1, "сдать справку"]}},
    ],
)
def test_guard_rejects_text(payload):
    with pytest.raises(AggregateViolation):
        assert_aggregate_only(payload)


# --- complete() ---------------------------------------------------------------

async def test_aggregate_goes_to_gigachat_as_json_and_counts(db, clock):
    giga = StubProvider("gigachat", paid=True)
    llm = make_llm(db, clock, [giga])
    result = await llm.complete("rhythm", {"required": []}, "aggregate", system="s", content={"n": 3})
    assert result == {"ok": "gigachat"}
    assert json.loads(giga.requests[0].content) == {"n": 3}
    assert await llm.paid_calls_today() == 1  # aggregates share the daily ceiling


async def test_aggregate_with_text_never_reaches_providers(db, clock):
    giga = StubProvider("gigachat", paid=True)
    llm = make_llm(db, clock, [giga])
    with pytest.raises(AggregateViolation):
        await llm.complete("rhythm", {}, "aggregate", system="s", content={"note": "личный текст"})
    assert giga.requests == []


async def test_text_is_redacted(db, clock):
    giga = StubProvider("gigachat", paid=True)
    llm = make_llm(db, clock, [giga])
    await llm.complete("parse", {}, "text", system="s", content="оплатить 4111 1111 1111 1111 до пт")
    assert "4111" not in giga.requests[0].content


async def test_daily_budget(db, clock):
    paid = StubProvider("gigachat", paid=True)
    llm = make_llm(db, clock, [paid], limit=2)
    await llm.complete("parse", {}, "text", system="s", content="a")
    await llm.complete("parse", {}, "text", system="s", content="b")
    with pytest.raises(BudgetExceeded):
        await llm.complete("parse", {}, "text", system="s", content="c")
    assert await llm.budget_exhausted()


# --- ics ----------------------------------------------------------------------

def _item(**kw):
    base = dict(type=ItemType.DEADLINE, title="лаба 3", status=ItemStatus.ACTIVE,
                start_at=datetime(2026, 11, 9, tzinfo=MSK), all_day=True)
    base.update(kw)
    return Item(**base)


def test_deadline_is_all_day_with_two_alarms():
    ics = build_ics(_item(), description="link", now=datetime(2026, 10, 16, tzinfo=MSK))
    assert "DTSTART;VALUE=DATE:20261109" in ics
    assert "DTEND;VALUE=DATE:20261110" in ics
    assert ics.count("BEGIN:VALARM") == 2


def test_done_item_has_check_and_no_alarm():
    ics = build_ics(_item(status=ItemStatus.DONE), description="", now=datetime(2026, 10, 16, tzinfo=MSK))
    assert "SUMMARY:✓ лаба 3" in ics
    assert "VALARM" not in ics


def test_timed_event_with_timezone_and_rrule():
    item = _item(type=ItemType.EVENT, all_day=False, start_at=datetime(2026, 10, 21, 14, 0, tzinfo=MSK),
                 meta={"rrule": "FREQ=WEEKLY;BYDAY=MO,WE,FR"})
    ics = build_ics(item, description="", now=datetime(2026, 10, 16, tzinfo=MSK))
    assert "DTSTART;TZID=Europe/Moscow:20261021T140000" in ics
    assert "DTEND;TZID=Europe/Moscow:20261021T150000" in ics
    assert "RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR" in ics
    assert "BEGIN:VTIMEZONE" in ics


async def test_items_from_db_keep_a_real_timezone(db, clock):
    items = ItemsRepo(db, clock)
    saved = await items.insert(_item(type=ItemType.EVENT, all_day=False,
                                     start_at=datetime(2026, 10, 21, 14, 0, tzinfo=MSK)))
    loaded = await items.get(saved.id)
    ics = build_ics(loaded, description="", now=clock.now())
    assert "DTSTART;TZID=Europe/Moscow:20261021T140000" in ics
    assert "UTC+03:00" not in ics


# --- reconcile ----------------------------------------------------------------

async def test_reconcile_creates_updates_and_deletes(db, clock):
    items = ItemsRepo(db, clock)
    cal = FakeCalendar()
    sync = CalendarSync(cal, items, clock)
    item = await items.insert(_item())
    item = await sync.reconcile(item)
    assert item.calendar_uid in cal.events
    events = await cal.events_between(datetime(2026, 11, 1, tzinfo=MSK), datetime(2026, 11, 30, tzinfo=MSK))
    assert [e.summary for e in events] == ["лаба 3"] and events[0].all_day

    item = await sync.reconcile(await items.update(item.copy(status=ItemStatus.DROPPED)))
    assert item.calendar_uid is None and cal.events == {}


async def test_reconcile_failure_marks_pending_and_retry(db, clock):
    items = ItemsRepo(db, clock)
    cal = FakeCalendar()
    cal.fail = True
    sync = CalendarSync(cal, items, clock)
    item = await sync.reconcile(await items.insert(_item()))
    assert item.meta.get("calendar_pending")
    cal.fail = False
    clock.set(clock.now() + timedelta(minutes=5))  # the first retry waits 5 minutes
    assert await sync.retry_pending() == 1
    assert not (await items.get(item.id)).meta.get("calendar_pending")
    assert len(cal.events) == 1


async def test_recurring_events_expand(db, clock):
    cal = FakeCalendar()
    item = _item(type=ItemType.EVENT, all_day=False, start_at=datetime(2026, 10, 19, 19, 0, tzinfo=MSK),
                 meta={"rrule": "FREQ=WEEKLY;BYDAY=MO,WE,FR;COUNT=6"})
    await cal.put("x", build_ics(item, description="", now=clock.now()))
    start = datetime(2026, 10, 19, tzinfo=MSK)
    events = await cal.events_between(start, start + timedelta(days=7))
    assert len(events) == 3
