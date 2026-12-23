"""Telegram may deliver one update twice (a restart before the offset is confirmed, a 502 on getUpdates): the
second copy never reaches a handler. An edit is a new update of the same message: not a copy."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from aiogram.types import Message, Update, User

from planner.services.housekeeping import housekeeping
from tests import test_capture
from tests.test_capture import BOT, FORUM, OWNER, news, says

env = test_capture.env


def update(text, *, update_id, msg_id, edited=False):
    when = int(datetime(2026, 10, 16, 9, 5, tzinfo=timezone.utc).timestamp()) if edited else None
    msg = Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=timezone.utc), chat=FORUM,
                  from_user=User(id=OWNER, is_bot=False, first_name="P"), text=text, message_thread_id=BOT,
                  is_topic_message=True, edit_date=when)
    return Update(update_id=update_id, **({"edited_message": msg} if edited else {"message": msg}))


async def twice(env, upd):
    await env.dp.feed_update(env.bot, upd)
    await env.dp.feed_update(env.bot, upd)


def activity(env):
    return len(env.llm.calls) + len(env.tg.sent) + sum(s.edits for s in env.tg.sent)


async def test_the_same_news_twice_is_one_item_and_one_receipt(env, caplog):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить воду")
    with caplog.at_level(logging.INFO):
        await twice(env, update("купить воду", update_id=7001, msg_id=401))
    assert len(await test_capture.open_items(env, "купить воду")) == 1
    assert sum(s.text.startswith("📌") for s in env.tg.sent) == 1
    assert "7001" in caplog.text


async def test_the_same_remind_twice_is_one_reminder(env):
    env.llm.responses["assistant"] = says()
    await twice(env, update("напомни в 18 позвонить маме", update_id=7002, msg_id=402))
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM reminders") == 1


async def test_an_edit_of_a_seen_message_is_not_a_copy(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить воду")
    await env.dp.feed_update(env.bot, update("купить воду", update_id=7003, msg_id=403))
    seen = activity(env)
    await env.dp.feed_update(env.bot, update("купить воду и хлеб", update_id=7004, msg_id=403, edited=True))
    assert activity(env) > seen  # the edit was handled


async def test_housekeeping_forgets_updates_older_than_a_day(env, clock):
    await env.dp.feed_update(env.bot, update("привет", update_id=7005, msg_id=405))
    clock.set(clock.now() + timedelta(days=2))
    await housekeeping(env.ctx)
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM seen_updates") == 0


async def test_a_shutdown_waits_for_an_update_waiting_to_be_marked(env):
    """In flight before the mark: a shutdown that waited for nothing would close the base with the mark in it and
    the owner's message never handled; the next process would drop it as already seen."""
    env.llm.responses["assistant"] = news(topic="summary", lines="купить воду")
    release = asyncio.Event()

    async def job():  # a scheduler job holding the owner's base, in flight itself
        async with env.ctx.db.transaction():
            await release.wait()

    job_task = asyncio.create_task(env.ctx.inflight.run(job()))
    await asyncio.sleep(0)
    upd_task = asyncio.create_task(env.dp.feed_update(env.bot, update("купить воду", update_id=9001, msg_id=901)))
    await asyncio.sleep(0.05)  # the update waits for the base's lock
    assert upd_task in env.ctx.inflight
    waiter = asyncio.create_task(env.ctx.inflight.wait(grace=5))
    await asyncio.sleep(0)
    release.set()
    await waiter
    assert upd_task.done()  # the shutdown went on only once the update was handled
    await upd_task
    await job_task
