"""The owner's rules with the LIVE defaults (most tests run with spec defaults such as cards on): the bot writes
only into its «бот» topic, keeps silent about plan lines, never pins, checks the plan in the evening."""

from datetime import timedelta

import pytest

from planner.bot.quiet import QuietTopics
from planner.models import ItemStatus
from planner.settings import DEFAULT_SETTINGS
from tests.fakes import make_env, make_msg

BOT_THREAD = 90


async def _owner_env(db, clock, features=()):
    e = await make_env(db, clock, features=list(features))
    for key in ("ask_mood", "rhythm"):  # make_env switches these to spec values; restore live ones
        await e.ctx.kv.set(key, DEFAULT_SETTINGS[key])
    await e.ctx.topics.upsert(BOT_THREAD, "бот")
    return e


@pytest.fixture
async def owner(db, clock):
    return await _owner_env(db, clock)


def test_live_defaults_hold_the_owners_rules():
    assert {"summary", "itmo"} <= set(DEFAULT_SETTINGS["quiet_topics"])
    assert "confirm_cards" not in DEFAULT_SETTINGS  # no approval cards: the mode is gone
    assert "week_board" not in DEFAULT_SETTINGS  # the bot never pins: the pinned week is gone
    assert DEFAULT_SETTINGS["evening_check"] is True  # the evening only checks the plan
    assert DEFAULT_SETTINGS["bot_topic"] == "bot"
    assert DEFAULT_SETTINGS["rhythm"] is False  # read, don't ask: no daily questions, no Sunday portrait


@pytest.mark.parametrize("thread", [10, 20])  # summary, itmo
async def test_sends_aimed_at_summary_or_itmo_land_in_the_bot_topic(owner, thread):
    assert await QuietTopics(owner.ctx).target(thread) == (True, BOT_THREAD)


async def test_a_plan_line_is_taken_silently(owner):
    (item,) = await owner.ctx.intake.handle_message(make_msg("занести справку", 1))
    assert item.status == ItemStatus.ACTIVE
    assert owner.tg.sent == [] and owner.tg.reactions == [(1, "👌")]  # no card, only a reaction
    assert owner.tg.pins == []


async def test_a_plan_line_over_a_waiting_draft_makes_it_active(owner):
    from planner.models import Item, ItemType

    from tests.fakes import CHAT

    (draft,) = await owner.ctx.actions.propose([Item(type=ItemType.TASK, title="занести справку", topic="summary",
                                                     source_chat_id=CHAT, source_msg_id=99)])  # from a photo
    await owner.ctx.intake.handle_message(make_msg("занести справку", 3))
    assert (await owner.ctx.items.get(draft.id)).status == ItemStatus.ACTIVE  # adopted and active


# --- closing rules for deleted and struck-out lines -----------------------------------

async def _plan(owner, text, edited=None, struck=None):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    msg = make_msg(text, 50, struck=struck,
                   edited=datetime(2026, 10, 16, 13, 0, tzinfo=ZoneInfo("Europe/Moscow")) if edited else None)
    return await (owner.ctx.intake.handle_edit(msg) if edited else owner.ctx.intake.handle_message(msg))


async def test_a_struck_routine_keeps_the_series_and_marks_today(db, clock):
    """The mark is written by the proactive feature (it listens for the struck line), so it is loaded here: the old
    version asserted the mark under an `if` on that feature, which make_env never loads, and so asserted nothing."""
    from planner.features.proactive import ProactiveFeature
    from planner.features.proactive.routines import status_on

    owner = await _owner_env(db, clock, [ProactiveFeature()])
    (series,) = await _plan(owner, "каждую пт купить воду")
    line = "каждую пт купить воду"
    await _plan(owner, line, edited=True, struck=[(0, len(line))])
    item = await owner.ctx.items.get(series.id)
    assert item.status == ItemStatus.ACTIVE  # the series lives on
    today = owner.clock.today()
    assert await status_on(owner.ctx.db, series.id, today) == "done"
    assert await status_on(owner.ctx.db, series.id, today + timedelta(days=7)) is None  # only today's occurrence


async def test_a_deleted_routine_is_dropped(owner):
    (series, keep) = await _plan(owner, "каждую пт купить воду\nзанести справку")
    await _plan(owner, "занести справку", edited=True)
    assert (await owner.ctx.items.get(series.id)).status == ItemStatus.DROPPED


async def test_a_deleted_far_deadline_is_dropped_not_done(owner):
    owner.llm.rules["курсач"] = {"type": "deadline", "date": "2026-12-20"}
    (far, keep) = await _plan(owner, "курсач\nзанести справку")
    await _plan(owner, "занести справку", edited=True)
    assert (await owner.ctx.items.get(far.id)).status == ItemStatus.DROPPED


async def test_a_rewritten_plan_is_not_counted_as_work(owner):
    lines = [f"дело {n}" for n in range(8)]
    await _plan(owner, "\n".join(lines))
    await _plan(owner, "новая неделя", edited=True)
    closed = await owner.ctx.db.fetchval("SELECT COUNT(*) FROM plan_events WHERE kind = 'day_closed'")
    assert closed == 0


async def test_the_fallback_ping_and_the_failure_reports_follow_the_bot_topic_setting(db, clock):
    from planner.services.notify import ping_owner
    from tests.fakes import telegram_error

    env = await make_env(db, clock)
    await env.ctx.kv.set("bot_topic", "rhythm")  # the «бот» chat moved to another topic (thread 80 in make_env)
    env.tg.fail_next("send", telegram_error("forbidden"))  # he never pressed Start in private
    await ping_owner(env.ctx, "пора", who="test")
    assert [(s.thread_id, s.text) for s in env.tg.sent] == [(80, "пора")]
