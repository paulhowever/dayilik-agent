"""The heartbeat follows real Telegram successes; a 409 Conflict leaves a marker for the watchdog."""

import pytest
from aiogram.exceptions import TelegramConflictError, TelegramNetworkError
from aiogram.methods import GetMe, GetUpdates

from planner import liveness
from planner.liveness import CONFLICT_FILE, FRESH_SECONDS, TelegramLiveness
from tests.fakes import make_env, test_bot

BOT = test_bot()


def _ok():
    async def make_request(bot, m):
        return []
    return make_request


def _raises(exc):
    async def make_request(bot, m):
        raise exc
    return make_request


async def test_a_successful_call_makes_it_fresh(tmp_path):
    mw = TelegramLiveness(tmp_path)
    assert not mw.fresh()
    await mw(_ok(), BOT, GetUpdates())
    assert mw.fresh()
    assert mw.last_ok is not None
    assert not mw.fresh(now=mw.last_ok + FRESH_SECONDS + 1)


async def test_a_failed_call_does_not_count(tmp_path):
    mw = TelegramLiveness(tmp_path)
    with pytest.raises(TelegramNetworkError):
        await mw(_raises(TelegramNetworkError(GetUpdates(), "down")), BOT, GetUpdates())
    assert not mw.fresh()


async def test_conflict_writes_the_marker_and_success_removes_it(tmp_path):
    mw = TelegramLiveness(tmp_path)
    for _ in range(2):
        with pytest.raises(TelegramConflictError):
            await mw(_raises(TelegramConflictError(GetUpdates(), "Conflict")), BOT, GetUpdates())
    assert (tmp_path / CONFLICT_FILE).exists()
    assert mw.in_conflict and not mw.fresh()
    await mw(_ok(), BOT, GetMe())  # another call working is not the end of the conflict
    assert (tmp_path / CONFLICT_FILE).exists()
    await mw(_ok(), BOT, GetUpdates())
    assert not (tmp_path / CONFLICT_FILE).exists()
    assert not mw.in_conflict


async def test_a_marker_left_by_an_earlier_run_goes_on_the_first_poll(tmp_path):
    (tmp_path / CONFLICT_FILE).write_text("old")
    mw = TelegramLiveness(tmp_path)
    await mw(_ok(), BOT, GetUpdates())
    assert not (tmp_path / CONFLICT_FILE).exists()


async def test_heartbeat_waits_for_telegram(db, clock, tmp_path, monkeypatch):
    from planner.scheduler import _heartbeat_job

    env = await make_env(db, clock, data_dir=str(tmp_path))
    mw = TelegramLiveness(tmp_path)
    monkeypatch.setattr(liveness, "TELEGRAM", mw)
    await _heartbeat_job(env.ctx)
    assert not (tmp_path / "heartbeat").exists()  # no successful call yet
    await mw(_ok(), BOT, GetUpdates())
    await _heartbeat_job(env.ctx)
    assert (tmp_path / "heartbeat").exists()
    (tmp_path / "heartbeat").unlink()
    mw.last_ok = (mw.last_ok or 0) - FRESH_SECONDS - 1  # polling stalled
    await _heartbeat_job(env.ctx)
    assert not (tmp_path / "heartbeat").exists()
