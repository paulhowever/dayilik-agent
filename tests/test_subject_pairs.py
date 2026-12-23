"""Classes carry their subject: a my.itmo lesson is its subject's,
a class of the setting `classes` is the subject its title names; and a class with a subject is still a class —
nowhere work is listed does it show up."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.features.proactive import ProactiveFeature
from planner.features.schedule import service as schedule
from planner.models import Item, ItemStatus, ItemType
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")
LANG = "Английский язык"


@pytest.fixture
async def env(db, clock):
    clock.set(datetime(2026, 11, 16, 9, 0, tzinfo=MSK))
    return await make_env(db, clock, features=[ProactiveFeature()])


async def test_a_class_of_the_setting_is_the_subject_its_title_names(env):
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title=f"{LANG} (практика)", topic="itmo",
                                    status=ItemStatus.ACTIVE, start_at=datetime(2026, 11, 19, 10, 0, tzinfo=MSK),
                                    meta={"source": "myitmo:9:2026-11-19", "schedule_key": "myitmo"}))
    await env.ctx.glossary.upsert_many({"английский": LANG}, source="pinned")
    await env.ctx.kv.set("classes", [
        {"key": "eng", "title": "английский (обяз.)", "day": "mon", "start": "10:00", "end": "11:30"},
        {"key": "focus", "title": "фокус: лабы", "day": "mon", "start": "11:30", "end": "13:00"}])
    await schedule.sync_weekly(env.ctx)
    by_key = {i.meta["schedule_key"]: i for i in await env.ctx.items.query(statuses=[ItemStatus.ACTIVE])}
    assert by_key["eng"].subject == LANG and by_key["focus"].subject is None
    assert await schedule.sync_weekly(env.ctx) == 0  # the subject is no change on every restart
