"""A person's token ceilings hold for parallel messages too: the check, the call and the count
are one step, so N messages at zero usage do not all pass."""

import asyncio
import time

from planner.llm.base import LLM, Reserved, TokenLimits
from planner.repo.small import UsageRepo


class SlowProvider:
    paid = True

    def __init__(self):
        self.lock = asyncio.Lock()  # GigaChatProvider._one_stream
        self.calls = 0

    async def complete(self, req):
        async with self.lock:
            await asyncio.sleep(0.01)
            self.calls += 1
            req.usage = {"model": "GigaChat-2-Max", "prompt": 15_000, "completion": 5_000}
            return {"ok": True}


SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


def _llm(db, clock, provider, **kw):
    return LLM(providers={"gigachat": provider}, usage=UsageRepo(db), clock=clock, paid_daily_limit=300,
               only_model="GigaChat-2-Max", session_tag="u1",
               limits=TokenLimits(40_000, 1_000_000, 120_000, None, **kw))


async def test_parallel_calls_do_not_bypass_the_daily_tokens(db, clock):
    provider = SlowProvider()
    llm = _llm(db, clock, provider)
    await asyncio.gather(*(llm.complete("parse", SCHEMA, "text", system="s", content="x") for _ in range(6)),
                         return_exceptions=True)
    assert provider.calls == 2, f"{provider.calls} calls passed a 40k ceiling at 20k each"


async def test_people_share_one_lock_for_the_group_ceiling(db, clock):
    """The 120k of everyone together: two people's parallel calls are counted one after another too."""
    provider = SlowProvider()
    lock, reserved = asyncio.Lock(), Reserved()  # shared by the people, as in tenant_llm
    spent = UsageRepo(db)

    async def group_today():
        today = clock.today()
        return sum(p + c for p, c in (await spent.tokens_between(today, today)).values())

    a = LLM(providers={"gigachat": provider}, usage=spent, clock=clock, paid_daily_limit=300,
            only_model="GigaChat-2-Max", session_tag="u1",
            limits=TokenLimits(1_000_000, 1_000_000, 20_000, group_today, lock=lock, reserved=reserved))
    b = LLM(providers={"gigachat": provider}, usage=spent, clock=clock, paid_daily_limit=300,
            only_model="GigaChat-2-Max", session_tag="u2",
            limits=TokenLimits(1_000_000, 1_000_000, 20_000, group_today, lock=lock, reserved=reserved))
    await asyncio.gather(a.complete("parse", SCHEMA, "text", system="s", content="x"),
                         b.complete("parse", SCHEMA, "text", system="s", content="x"), return_exceptions=True)
    assert provider.calls == 1


class SleepyProvider:
    """A model that answers in `delay` s and lets calls overlap (Claude over HTTP; no GigaChat stream lock)."""
    name = "claude"
    paid = True

    def __init__(self, delay):
        self.delay = delay

    async def complete(self, req):
        await asyncio.sleep(self.delay)
        req.usage = {"model": "claude", "prompt": 4_000, "completion": 150}
        return {"ok": True}


async def test_two_people_are_answered_in_one_model_time_not_two(db, clock):
    """The lock covers the check and the count, not the model call."""
    delay = 0.3
    provider = SleepyProvider(delay)
    lock, reserved = asyncio.Lock(), Reserved()

    def person(tag):
        return LLM(providers={"claude": provider}, usage=UsageRepo(db), clock=clock, paid_daily_limit=300,
                   session_tag=tag, limits=TokenLimits(1_000_000, 10_000_000, 100_000_000, None, lock=lock,
                                                       reserved=reserved))

    started = time.monotonic()
    await asyncio.gather(*(person(t).complete("assistant", SCHEMA, "text", system="s", content="x")
                           for t in ("u1", "u2")))
    elapsed = time.monotonic() - started
    assert elapsed < delay * 1.6, f"two answers took {elapsed:.2f} s for a {delay} s model: they went one by one"
    assert reserved.total == 0, "the reservation is released after the call"
