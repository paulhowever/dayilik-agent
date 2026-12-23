"""Forgetting a fact is one journal group (save_setting), so /undo brings it back — in the chat
(/memory -N, /memory clear) and in the Mini App alike."""

from __future__ import annotations

import pytest

from planner.services.chat_actions import memory
from tests.fakes import make_env

FACTS = [{"text": "зал теперь вт и чт", "at": "2026-11-01"}, {"text": "по средам занят", "at": "2026-11-02"},
         {"text": "кофе без сахара", "at": "2026-11-03"}]


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    await e.ctx.kv.set("memory_facts", [dict(f) for f in FACTS])
    return e


async def test_forget_one_is_undone_by_undo(env):
    gone = await memory.forget(env.ctx, 2, "по средам занят")
    assert gone == "по средам занят"
    assert [f["text"] for f in await env.ctx.kv.get("memory_facts")] == ["зал теперь вт и чт", "кофе без сахара"]
    await env.ctx.actions.undo_last()
    assert await env.ctx.kv.get("memory_facts") == FACTS


async def test_forget_with_a_stale_text_deletes_nothing(env):
    with pytest.raises(memory.ListChanged):
        await memory.forget(env.ctx, 2, "кофе без сахара")  # the list changed from the chat: number 2 is another fact
    with pytest.raises(memory.ListChanged):
        await memory.forget(env.ctx, 9, "")
    assert await env.ctx.kv.get("memory_facts") == FACTS


async def test_forget_all_is_undone_by_undo(env):
    assert await memory.forget_all(env.ctx) == 3
    assert await env.ctx.kv.get("memory_facts") == []
    await env.ctx.actions.undo_last()
    assert await env.ctx.kv.get("memory_facts") == FACTS


async def test_chat_commands_go_through_the_journal(env):
    assert await memory.memory_command(env.ctx, "-2") == "Забыл: «по средам занят»"
    await env.ctx.actions.undo_last()
    assert await env.ctx.kv.get("memory_facts") == FACTS
    assert (await memory.memory_command(env.ctx, "clear")).startswith("Забыл всё")
    assert await env.ctx.kv.get("memory_facts") == []
    await env.ctx.actions.undo_last()
    assert await env.ctx.kv.get("memory_facts") == FACTS


async def test_forget_log_has_no_fact_text(env, caplog):
    import logging

    with caplog.at_level(logging.INFO):  # aiosqlite logs SQL params at DEBUG: not our log
        await memory.forget(env.ctx, 1, "зал теперь вт и чт")
        await memory.forget_all(env.ctx)
    assert "зал" not in caplog.text and "кофе" not in caplog.text
