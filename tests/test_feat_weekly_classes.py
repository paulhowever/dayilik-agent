"""Class timetable: the setting `classes` becomes weekly events. The timetable is made up."""

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from planner.features.proactive import ProactiveFeature
from planner.features.proactive.evening import build_evening
from planner.features.proactive.morning import run_morning
from planner.features.schedule import ScheduleFeature, service
from planner.models import ItemStatus
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")
SUNDAY = datetime(2026, 10, 25, 17, 30, tzinfo=MSK)
CLASSES = [
    {"key": "lang", "title": "немецкий", "day": "tue", "start": "10:00", "end": "11:30", "every": "week"},
    {"key": "practice", "title": "практикум", "day": "tue", "start": "08:20", "end": "10:00", "every": "week"},
]


@pytest.fixture
async def env(db, clock):
    clock.set(SUNDAY)
    e = await make_env(db, clock, features=[ProactiveFeature(), ScheduleFeature()])
    await e.ctx.kv.set("classes", CLASSES)
    await service.sync_weekly(e.ctx)
    return e


async def _classes(env, key="lang"):
    return [i for i in await env.ctx.items.query(statuses=[ItemStatus.ACTIVE]) if i.meta.get("schedule_key") == key]


async def test_a_weekly_class_is_one_recurring_event(env):
    (lang,) = await _classes(env)
    assert lang.title == "немецкий" and lang.meta["rrule"] == "FREQ=WEEKLY;BYDAY=TU"
    assert (lang.start_at.date(), lang.start_at.hour, lang.start_at.minute) == (date(2026, 10, 27), 10, 0)
    assert (lang.end_at.hour, lang.end_at.minute) == (11, 30) and lang.topic == "itmo"
    assert await service.sync_weekly(env.ctx) == 0  # idempotent on every restart


async def test_a_block_that_ends_when_the_next_class_starts_is_its_own_event(env):
    (block,) = await _classes(env, "practice")
    assert block.title == "практикум" and block.meta["rrule"] == "FREQ=WEEKLY;BYDAY=TU"
    assert (block.start_at.hour, block.start_at.minute, block.end_at.hour, block.end_at.minute) == (8, 20, 10, 0)


async def test_changed_time_updates_the_same_event(env):
    classes = await env.ctx.kv.get("classes")
    next(c for c in classes if c["key"] == "lang")["start"] = "10:30"
    await env.ctx.kv.set("classes", classes)
    assert await service.sync_weekly(env.ctx) == 1
    (lang,) = await _classes(env)
    assert (lang.start_at.hour, lang.start_at.minute) == (10, 30)


async def test_settings_classes_syncs_at_once(env):
    from planner.bot.handlers_core import settings_answer

    classes = [c for c in await env.ctx.kv.get("classes") if c["key"] != "practice"]
    next(c for c in classes if c["key"] == "lang")["start"] = "10:30"
    await settings_answer(env.ctx, "classes " + json.dumps(classes, ensure_ascii=False))
    (lang,) = await _classes(env)
    assert (lang.start_at.hour, lang.start_at.minute) == (10, 30) and await _classes(env, "practice") == []


async def test_a_broken_classes_setting_drops_nothing(env):
    classes = await env.ctx.kv.get("classes")
    await env.ctx.kv.set("classes", [c for c in classes if c["key"] != "lang"] + [{"key": "lang", "day": "вторник"}])
    assert await service.sync_weekly(env.ctx) == 0
    assert len(await _classes(env)) == 1
    await env.ctx.kv.set("classes", "мусор")
    await service.sync_weekly(env.ctx)
    assert len(await _classes(env)) == 1 and len(await _classes(env, "practice")) == 1


async def test_a_class_shows_in_the_morning_of_its_day_but_not_in_evening_review(env):
    env.clock.set(datetime(2026, 10, 27, 9, 0, tzinfo=MSK))
    msg_id = await run_morning(env.ctx)
    assert "немецкий" in env.tg.messages[msg_id].text
    prompt = await build_evening(env.ctx, date(2026, 10, 27))
    assert prompt is None or all("немецкий" not in o.text for o in prompt.offers)
