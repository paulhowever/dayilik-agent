"""Usage metrics: one table of events in each person's own base (no texts, no ids), a 7-day line in /status."""

from datetime import timedelta

import pytest

from planner.bot.handlers_core import status_answer
from planner.services.housekeeping import housekeeping
from planner.services.metrics import KEEP
from tests.fakes import make_env


@pytest.fixture
async def env(db, clock, tmp_path):
    return await make_env(db, clock, calendar=False, data_dir=str(tmp_path))


async def rows(env) -> list[tuple[str, str]]:
    return [(r["kind"], r["key"]) for r in await env.ctx.db.fetchall("SELECT kind, key FROM usage_events ORDER BY id")]


async def test_note_stores_the_kind_and_the_key_only(env):
    await env.ctx.metrics.note("command", "dd")
    await env.ctx.metrics.note("brief", "morning")
    assert await rows(env) == [("command", "dd"), ("brief", "morning")]
    cols = {r["name"] for r in await env.ctx.db.fetchall("PRAGMA table_info(usage_events)")}
    assert cols == {"id", "at", "kind", "key"}


async def test_a_key_is_a_short_word_never_free_text(env):
    await env.ctx.metrics.note("command", "Купить молоко завтра!!" * 5)
    await env.ctx.metrics.note("error", "RuntimeError")
    kinds = await rows(env)
    assert kinds[1] == ("error", "runtimeerror")
    assert all(len(k) <= 32 and k.replace("_", "").isalnum() or k == "" for _, k in kinds)


async def test_a_failing_write_never_reaches_the_caller(env):
    await env.ctx.db.execute("DROP TABLE usage_events")
    await env.ctx.metrics.note("command", "dd")  # no exception


async def test_housekeeping_keeps_90_days(env):
    old = (env.ctx.clock.now() - KEEP - timedelta(days=1)).isoformat()
    await env.ctx.db.execute("INSERT INTO usage_events (at, kind, key) VALUES (?, 'command', 'old')", (old,))
    await env.ctx.metrics.note("command", "new")
    assert (await housekeeping(env.ctx))["usage_events"] == 1
    assert await rows(env) == [("command", "new")]


async def test_status_has_no_usage_line_without_events(env):
    assert "Использование" not in await status_answer(env.ctx)


async def test_status_shows_the_top_and_the_share_of_corrections(env):
    for _ in range(10):
        await env.ctx.metrics.note("capture", "recorded")
    for _ in range(2):
        await env.ctx.metrics.note("capture", "wrong")
    await env.ctx.metrics.note("command", "undo")
    for _ in range(4):
        await env.ctx.metrics.note("command", "dd")
    old = (env.ctx.clock.now() - timedelta(days=8)).isoformat()
    await env.ctx.db.execute("INSERT INTO usage_events (at, kind, key) VALUES (?, 'command', 'pairs')", (old,))
    text = await status_answer(env.ctx)
    assert "Использование за 7 дней: capture:recorded 10 · command:dd 4 · capture:wrong 2 · command:undo 1" in text
    assert "pairs" not in text
    assert "Исправления: 3 из 10 записей (30%) — «Не то» 2, /undo 1" in text


async def test_status_with_corrections_but_no_records(env):
    await env.ctx.metrics.note("command", "undo")
    assert "Исправления: 1 (записей нет) — «Не то» 0, /undo 1" in await status_answer(env.ctx)
