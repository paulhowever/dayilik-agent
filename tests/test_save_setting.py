"""One way to write a setting: the hooks of its key run whichever path saved it."""

import json

import pytest

from planner.features.proactive import ProactiveFeature
from planner.features.schedule import ScheduleFeature
from planner.services.chat_actions import Proposed, _setting
from tests.fakes import make_env


@pytest.fixture
async def env(db, clock):
    return await make_env(db, clock, features=[ProactiveFeature(), ScheduleFeature()])


def _classes_with_english_at_16():
    return [{"key": "eng", "title": "английский", "day": "mon", "start": "16:00", "end": "17:30", "every": "week"}]


async def _english_hour(env):
    items = await env.ctx.items.query()
    return next(i.start_at.hour for i in items if i.meta.get("schedule_key") == "eng")


async def test_a_chat_action_setting_runs_the_hooks_of_its_key(env):
    classes = _classes_with_english_at_16()
    await _setting(env.ctx, Proposed("setting", "classes " + json.dumps(classes, ensure_ascii=False)))
    assert await _english_hour(env) == 16
