"""/hide and the «скрыть» button go through save_setting: /undo takes the hide back, not
the change before it."""

from __future__ import annotations

import pytest

from planner.bot.handlers_core import guest_settings_answer
from planner.features.study import hide_text
from tests.fakes import make_env
from tests.test_tenants import tenant_of


@pytest.fixture(autouse=True, scope="module")
def feature_settings():
    from planner.features import load_features
    from planner.settings import register

    for feature in load_features():
        register(*feature.settings())


@pytest.fixture
async def guest(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    yield t
    await t.db.close()


async def test_undo_after_hide_takes_back_the_hide_not_the_change_before(guest):
    await guest.kv.set("study_group", True)  # he joined the group's study layer
    await guest_settings_answer(guest, "morning_time 08:30")  # an earlier change of his, journaled
    assert await guest.kv.get("morning_time") == "08:30"

    await hide_text(guest, "физра")  # /hide физра
    assert await guest.kv.get("study_hide") == ["физра"]

    await guest.actions.undo_last()  # /undo: his last action is the hide
    assert (await guest.kv.get("study_hide"), await guest.kv.get("morning_time")) == ([], "08:30")


async def test_undo_after_unhide_puts_the_hide_back(guest):
    await hide_text(guest, "физра")
    from planner.features.study import unhide_text

    await unhide_text(guest, "физра")
    await guest.actions.undo_last()
    assert await guest.kv.get("study_hide") == ["физра"]
