"""The morning sticker as a guest's own option: `morning_sticker`, off by default, the
public pack hotcherry after his scheduled morning, in his DM, under his quiet hours. The owner uses ping_stickers."""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from planner.bot.handlers_core import guest_settings_answer
from planner.features.proactive.morning import run_morning
from planner.models import Item, ItemType
from planner.packs import guest_setting_keys
from planner.services import rights
from planner.settings import REGISTRY, editable_keys, kind_of
from planner.text import guest_settings
from tests.fakes import make_env, prod_guest_features
from tests.test_tenants import UID, tenant_of

MSK = ZoneInfo("Europe/Moscow")
DAY = date(2026, 10, 16)


@pytest.fixture(autouse=True, scope="module")
def feature_settings():
    from planner.features import load_features
    from planner.settings import register

    for feature in load_features():
        register(*feature.settings())


@pytest.fixture
async def guest(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path, features=prod_guest_features())
    clock.set(datetime.combine(DAY, time(9, 0), tzinfo=MSK))
    t.tg.sticker_sets["hotcherry"] = ["S1"]
    (item,) = await t.actions.propose([Item(type=ItemType.TASK, title="дз", topic="summary",
                                            start_at=datetime.combine(DAY, time(0, 0), tzinfo=MSK), all_day=True)])
    await t.actions.accept(item.id)
    yield t
    await t.db.close()


def test_the_switch_is_a_guest_key_off_by_default_on_the_time_screen():
    assert "morning_sticker" in editable_keys() and "morning_sticker" in guest_setting_keys()
    spec = REGISTRY["morning_sticker"]
    assert spec.default is False and kind_of(spec) == "flag" and spec.screen == "time" and spec.title and spec.doc
    assert "morning_sticker" in guest_settings.DOCS and "morning_sticker" in guest_settings.EXAMPLES
    assert "morning_sticker" in guest_settings.FORMATS


async def test_a_guest_switches_it_through_settings(guest):
    assert rights.can_edit(guest, "morning_sticker") and await guest.kv.get("morning_sticker") is False
    assert "вкл" in await guest_settings_answer(guest, "morning_sticker on")
    assert await guest.kv.get("morning_sticker") is True
    await guest_settings_answer(guest, "morning_sticker off")
    assert await guest.kv.get("morning_sticker") is False


async def test_with_it_on_the_morning_sends_one_sticker_to_his_dm(guest):
    await guest.kv.set("morning_sticker", True)
    assert await run_morning(guest)
    assert guest.tg.stickers == [("S1", UID, None)]


async def test_with_it_off_there_is_no_sticker(guest):
    assert await run_morning(guest)
    assert guest.tg.stickers == []


async def test_quiet_hours_keep_the_sticker_back_with_the_morning(guest):
    await guest.kv.set("morning_sticker", True)
    await guest.kv.set("quiet_hours", "00:00-23:59")
    await run_morning(guest)
    assert guest.tg.stickers == []
