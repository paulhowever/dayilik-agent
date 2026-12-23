"""Data-integrity races: two tasks over one row, each test is one such
scenario on synthetic items."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType
from planner.services.actions import StaleItem
from tests.fakes import CHAT, make_env

MSK = ZoneInfo("Europe/Moscow")


@pytest.fixture
async def env(db, clock, tmp_path):
    return await make_env(db, clock, data_dir=str(tmp_path))


async def a_class(env) -> Item:
    return await env.ctx.items.insert(Item(
        type=ItemType.EVENT, title="пара А (лекция)", topic="itmo", status=ItemStatus.ACTIVE, all_day=False,
        start_at=datetime(2026, 10, 20, 11, 30, tzinfo=MSK), end_at=datetime(2026, 10, 20, 13, 0, tzinfo=MSK)))


# --- a sync writes a whole item from a snapshot read before the owner's change --------------------------------

async def test_a_background_save_from_a_stale_snapshot_leaves_the_owners_change(env):
    item = await a_class(env)
    seen = await env.ctx.items.get(item.id)  # the sync read the plan
    await env.ctx.actions.done(item.id)  # the owner pressed ✅ meanwhile
    async with env.ctx.actions.group("myitmo", actor="bot", background=True) as g:
        await g.save(seen, seen.copy(start_at=datetime(2026, 10, 20, 12, 0, tzinfo=MSK)))
    now = await env.ctx.items.get(item.id)
    assert now.status == ItemStatus.DONE and now.start_at == item.start_at  # skipped until the next round


async def test_an_owners_save_from_a_stale_snapshot_is_an_error_not_a_silent_overwrite(env):
    item = await a_class(env)
    seen = await env.ctx.items.get(item.id)
    await env.ctx.actions.done(item.id)
    with pytest.raises(StaleItem):
        async with env.ctx.actions.group("edit") as g:
            await g.save(seen, seen.copy(title="пара Б"))
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.DONE


# --- /undo reads the journal inside its transaction ------------------------------------------------------------

async def test_two_undos_at_once_take_back_one_action_once(env):
    import asyncio

    item = await a_class(env)  # no journal: the rename below is the only action to undo
    await env.ctx.actions.update(item.id, title="пара Б")
    got = await asyncio.gather(env.ctx.actions.undo(), env.ctx.actions.undo())
    assert sorted(len(r) for r in got) == [0, 1]
    undo_groups = await env.ctx.db.fetchall("SELECT DISTINCT group_id FROM journal WHERE action = 'undo'")
    assert len(undo_groups) == 1 and (await env.ctx.items.get(item.id)).title == "пара А (лекция)"


# --- a reply to «Время»: read, delete and act are one step ---------------------------------------------

async def test_a_time_reply_delivered_twice_sets_the_time_once_and_is_not_plan_text(env):
    """aiogram may hand the same update again after a restart: the second copy finds no prompt and must not fall
    through to the plan parse, «14:30» becoming a plan line."""
    import asyncio

    from planner.services.dispatch import dispatch_text
    from tests.fakes import make_msg

    item = await env.ctx.items.insert(Item(type=ItemType.TASK, title="задача А", topic="summary",
                                           status=ItemStatus.ACTIVE, all_day=True,
                                           start_at=datetime(2026, 10, 17, tzinfo=MSK)))
    prompt = await env.tg.send("Время?", thread_id=10)
    await env.ctx.pending.add(CHAT, prompt, "time", item.id)
    reply = make_msg("14:30", msg_id=901, reply_to=prompt)
    await asyncio.gather(dispatch_text(env.ctx, reply), dispatch_text(env.ctx, reply))
    await dispatch_text(env.ctx, reply)  # and once more, later
    changed = await env.ctx.items.get(item.id)
    assert not changed.all_day and env.ctx.clock.local(changed.start_at).hour == 14
    assert [i.id for i in await env.ctx.items.query()] == [item.id] and env.llm.calls == []
    groups = await env.ctx.db.fetchall("SELECT DISTINCT group_id FROM journal WHERE action = 'set_time'")
    assert len(groups) == 1


async def test_a_failed_time_change_keeps_the_prompt_for_another_answer(env, monkeypatch):
    from planner.services.dispatch import dispatch_text
    from tests.fakes import make_msg

    item = await env.ctx.items.insert(Item(type=ItemType.TASK, title="задача А", topic="summary",
                                           status=ItemStatus.ACTIVE, all_day=True,
                                           start_at=datetime(2026, 10, 17, tzinfo=MSK)))
    prompt = await env.tg.send("Время?", thread_id=10)
    await env.ctx.pending.add(CHAT, prompt, "time", item.id)

    async def boom(*args, **kwargs):
        raise RuntimeError("set_time failed")

    monkeypatch.setattr(env.ctx.actions, "set_time", boom)
    with pytest.raises(RuntimeError):
        await dispatch_text(env.ctx, make_msg("14:30", msg_id=901, reply_to=prompt))
    assert await env.ctx.pending.get(CHAT, prompt) is not None
