"""A sync that stays broken is told once in «бот», then not more often than every N days."""

from __future__ import annotations

from datetime import timedelta

from planner.services import broken
from tests.fakes import BOT_THREAD, make_env


async def env_with_bot(db, clock):
    env = await make_env(db, clock)
    await env.ctx.topics.upsert(BOT_THREAD, "бот")
    return env


def lines(env) -> list[str]:
    return [s.text for s in env.tg.sent]


async def test_two_failures_in_a_row_say_one_line_in_bot(db, clock):
    env = await env_with_bot(db, clock)
    assert await broken.failed(env.ctx, "myitmo", "my.itmo не отвечает") is True
    clock.set(clock.now() + timedelta(minutes=30))
    assert await broken.failed(env.ctx, "myitmo", "my.itmo не отвечает") is False
    assert lines(env) == ["my.itmo не отвечает"]
    assert env.tg.sent[0].thread_id == BOT_THREAD


async def test_after_n_days_still_broken_a_second_line(db, clock):
    env = await env_with_bot(db, clock)
    await broken.failed(env.ctx, "myitmo", "сломано")
    clock.set(clock.now() + timedelta(days=broken.DAYS) - timedelta(minutes=1))
    await broken.failed(env.ctx, "myitmo", "сломано")
    assert len(lines(env)) == 1
    clock.set(clock.now() + timedelta(minutes=2))
    await broken.failed(env.ctx, "myitmo", "сломано")
    assert lines(env) == ["сломано", "сломано"]


async def test_a_success_resets_it(db, clock):
    env = await env_with_bot(db, clock)
    await broken.failed(env.ctx, "myitmo", "сломано")
    await broken.fixed(env.ctx, "myitmo")
    await broken.failed(env.ctx, "myitmo", "сломано")  # broken again: a new first failure
    assert len(lines(env)) == 2


async def test_keys_are_apart(db, clock):
    env = await env_with_bot(db, clock)
    await broken.failed(env.ctx, "sheet:a", "a")
    await broken.failed(env.ctx, "sheet:b", "b")
    await broken.failed(env.ctx, "sheet:a", "a")
    assert lines(env) == ["a", "b"]


async def test_a_line_the_daily_limit_dropped_is_tried_at_the_next_failure(db, clock):
    env = await env_with_bot(db, clock)
    await env.ctx.kv.set("push_limit", 0)
    await broken.failed(env.ctx, "myitmo", "сломано")
    await env.ctx.kv.set("push_limit", 10)
    await broken.failed(env.ctx, "myitmo", "сломано")
    assert lines(env) == ["сломано"]
