"""One deadline over a model call with its retries and fallbacks: the SDK's own
timeout (60 s × 3 tries) outlives the shutdown's GRACE, so a message on a slow API would be cut by a deploy, and
Telegram never sends it again. Past the deadline the call is a provider failure: the caller's «down» path."""

import asyncio
import time

import pytest

from planner import lifecycle
from planner.llm import LLM, LLMRequest
from planner.llm import base as llm_base
from planner.llm.base import CallDeadline, ProviderUnavailable
from planner.repo import UsageRepo


class Hanging:
    name = "hanging"
    paid = True

    def __init__(self) -> None:
        self.calls = 0
        self.cancelled = False

    async def complete(self, req: LLMRequest):
        self.calls += 1
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class Backup:
    name = "backup"
    paid = True

    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, req: LLMRequest):
        self.calls += 1
        return {"ok": "backup"}


def test_the_deadline_ends_before_the_shutdown_stops_waiting():
    assert llm_base.CALL_DEADLINE < lifecycle.GRACE


async def test_a_hanging_provider_is_a_failure_at_the_deadline_not_after_three_minutes(db, clock, monkeypatch):
    monkeypatch.setattr(llm_base, "CALL_DEADLINE", 0.2)
    hanging = Hanging()
    llm = LLM(providers={"hanging": hanging}, usage=UsageRepo(db), clock=clock, paid_daily_limit=300)
    started = time.monotonic()
    with pytest.raises(CallDeadline):
        await llm.complete("assistant", {"required": []}, "text", system="s", content="a")
    assert time.monotonic() - started < 2
    assert hanging.cancelled  # the request does not go on in the background
    assert issubclass(CallDeadline, ProviderUnavailable)  # the callers' «model is down» path


async def test_the_fallback_gets_no_turn_once_the_deadline_is_spent(db, clock, monkeypatch):
    monkeypatch.setattr(llm_base, "CALL_DEADLINE", 0.2)
    backup = Backup()
    llm = LLM(providers={"hanging": Hanging(), "backup": backup}, usage=UsageRepo(db), clock=clock,
              paid_daily_limit=300, paid_order=["hanging", "backup"])
    with pytest.raises(CallDeadline):
        await llm.complete("assistant", {"required": []}, "text", system="s", content="a")
    assert backup.calls == 0


class OwnTimeout:
    name = "own"
    paid = True

    async def complete(self, req: LLMRequest):
        raise TimeoutError  # the provider's own, well before the deadline


async def test_a_providers_own_timeout_is_a_failure_with_a_fallback_not_the_deadline(db, clock):
    llm = LLM(providers={"own": OwnTimeout(), "backup": Backup()}, usage=UsageRepo(db), clock=clock,
              paid_daily_limit=300, paid_order=["own", "backup"])
    assert await llm.complete("assistant", {"required": []}, "text", system="s", content="a") == {"ok": "backup"}


async def test_the_wait_for_another_persons_call_counts_in_his_deadline(db, clock, monkeypatch):
    """The people's calls share one limits lock (planner/tenants.py): a call behind a hung one ends at its own
    deadline, not 75 s after the first."""
    from planner.llm.base import TokenLimits

    monkeypatch.setattr(llm_base, "CALL_DEADLINE", 0.2)
    limits = TokenLimits(10**9, 10**9, 10**9, None, lock=asyncio.Lock())
    llm = LLM(providers={"backup": Backup()}, usage=UsageRepo(db), clock=clock, paid_daily_limit=300, limits=limits)
    await limits.lock.acquire()  # another person's call is in the model
    try:
        started = time.monotonic()
        with pytest.raises(CallDeadline):
            await llm.complete("assistant", {"required": []}, "text", system="s", content="a")
        assert time.monotonic() - started < 2
    finally:
        limits.lock.release()
