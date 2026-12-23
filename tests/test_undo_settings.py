"""/undo is the last thing the owner did, a setting change too. The setting comes back
through save_setting, so its hooks run on the undo as they ran on the change; a background job's write is not his."""

import asyncio
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.bot.handlers_core import settings_answer
from planner.features.proactive import ProactiveFeature
from planner.features.schedule import ScheduleFeature
from planner.models import Item, ItemStatus, ItemType
from planner.services.setting_save import save_setting
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")


class SpyScheduler:
    def __init__(self) -> None:
        self.calls = 0

    async def reschedule(self) -> None:
        self.calls += 1


@pytest.fixture
async def env(db, clock):
    env = await make_env(db, clock, features=[ProactiveFeature(), ScheduleFeature()])
    env.ctx.scheduler = SpyScheduler()
    return env


async def _english_hour(env):
    items = await env.ctx.items.query()
    return next(i.start_at.hour for i in items if i.meta.get("schedule_key") == "eng")


async def _a_task(env) -> Item:
    item = Item(type=ItemType.TASK, title="купить молоко", topic="me", status=ItemStatus.ACTIVE, all_day=True,
                start_at=datetime(2026, 10, 20, tzinfo=MSK))
    return await env.ctx.items.insert(item)


async def test_settings_then_undo_brings_the_value_back_and_the_hooks_run(env):
    old = await env.ctx.kv.get("classes")
    classes = [dict(c) for c in old if c["key"] != "focus"]
    next(c for c in classes if c["key"] == "eng")["start"] = "16:00"
    await settings_answer(env.ctx, "classes " + json.dumps(classes, ensure_ascii=False))
    assert await _english_hour(env) == 16
    moved = env.ctx.scheduler.calls

    await env.ctx.actions.undo()
    assert await env.ctx.kv.get("classes") == old
    assert await _english_hour(env) != 16  # the classes hook put the plan back on the old time
    assert env.ctx.scheduler.calls == moved + 1  # and the jobs were re-armed


async def test_two_undos_do_not_take_back_one_setting_twice(env):
    await save_setting(env.ctx, "morning_time", "09:00")
    await save_setting(env.ctx, "morning_time", "09:30")
    await asyncio.gather(env.ctx.actions.undo(), env.ctx.actions.undo())
    assert await env.ctx.kv.get("morning_time") == "08:30"
    undo_groups = await env.ctx.db.fetchall("SELECT DISTINCT group_id FROM journal WHERE action = 'undo'")
    assert len(undo_groups) == 2
    await env.ctx.actions.undo()  # nothing of his is left: the undos themselves are not undone
    assert await env.ctx.kv.get("morning_time") == "08:30"


async def test_undo_after_a_setting_takes_back_the_setting_not_the_plan(env):
    item = await _a_task(env)
    await env.ctx.actions.done(item.id)
    await save_setting(env.ctx, "morning_time", "09:00")

    assert await env.ctx.actions.undo() == []
    assert await env.ctx.kv.get("morning_time") == "08:30"
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.DONE

    (back,) = await env.ctx.actions.undo()  # the next /undo: the deed before it
    assert back.status == ItemStatus.ACTIVE and await env.ctx.kv.get("morning_time") == "08:30"


async def test_a_background_setting_write_is_not_in_undo(env):
    item = await _a_task(env)
    await env.ctx.actions.done(item.id)
    await save_setting(env.ctx, "morning_time", "09:00", background=True)

    (back,) = await env.ctx.actions.undo()
    assert back.id == item.id and back.status == ItemStatus.ACTIVE
    assert await env.ctx.kv.get("morning_time") == "09:00"
    (entry,) = await env.ctx.db.fetchall("SELECT actor, group_id FROM journal WHERE action = 'setting'")
    assert entry["actor"] == "bot" and entry["group_id"].startswith("job:")


async def test_the_journal_keeps_the_key_and_both_values_only(env):
    await save_setting(env.ctx, "morning_time", "09:00")
    (row,) = await env.ctx.db.fetchall("SELECT * FROM journal WHERE action = 'setting'")
    assert row["item_id"] is None and row["actor"] == "user"
    assert json.loads(row["before"]) == {"key": "morning_time", "value": "08:30"}
    assert json.loads(row["after"]) == {"key": "morning_time", "value": "09:00"}


# --- a key written again after the change is not taken back -------------------------------------------------


async def test_undo_leaves_a_key_written_after_the_change_and_says_so(env):
    await save_setting(env.ctx, "morning_time", "09:00")
    await save_setting(env.ctx, "morning_time", "07:00", background=True)  # a job (or the Mini App) wrote it since
    moved = env.ctx.scheduler.calls

    restored, settings, stale, kept = await env.ctx.actions.undo_last()
    assert (restored, settings, stale, kept) == ([], [], ["morning_time"], [])
    assert await env.ctx.kv.get("morning_time") == "07:00"
    assert env.ctx.scheduler.calls == moved  # nothing changed: nothing re-armed
    assert await env.ctx.actions.undo_last() == ([], [], [], [])  # spent: the next /undo does not trip on it again


async def test_chat_undo_says_the_key_was_changed_since(env):
    from types import SimpleNamespace

    from planner.bot.handlers_core import undo

    said: list[str] = []

    async def reply(text: str) -> None:
        said.append(text)

    await save_setting(env.ctx, "morning_time", "09:00")
    await env.ctx.kv.set("morning_time", "07:00")
    await undo(SimpleNamespace(reply=reply), env.ctx)  # type: ignore[arg-type] - only .reply is used
    assert said == ["Не откатил настройку «Утренний план»: ключ уже поменяли."]
    assert await env.ctx.kv.get("morning_time") == "07:00"
