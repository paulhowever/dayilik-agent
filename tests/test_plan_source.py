"""What plan_source = board switches off or rewords: the pinned plan is not re-read,
the Sunday draft «in his format» is not sent, the assistant and the toasts never send him to a pin; /settings warns
when the plan is shown nowhere. pin keeps all of it as before."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from planner.bot.handlers_core import settings_answer
from planner.features.board import BoardFeature
from planner.features.proactive import ProactiveFeature
from planner.features.proactive.common import Target
from planner.features.proactive.weekly import run_weekly
from planner.models import Item, ItemStatus, ItemType
from planner.services import assistant, capture
from planner.services.pinned import sync_pinned
from tests.fakes import CHAT, make_env
from tests.test_pinned import PLAN, pinned

MSK = ZoneInfo("Europe/Moscow")
SUN = date(2026, 10, 18)


@pytest.fixture
async def env(db, clock):
    return await make_env(db, clock, features=[ProactiveFeature(), BoardFeature(delay=None)])


async def test_the_pin_is_not_re_read_in_board(env):
    env.tg.pinned_message = pinned(PLAN)
    await env.ctx.kv.set("plan_source", "board")
    assert await sync_pinned(env.ctx) is False and await env.ctx.items.open_items() == []
    await env.ctx.kv.set("plan_source", "pin")
    assert await sync_pinned(env.ctx) is True


async def _week(env):
    await env.ctx.items.insert(Item(type=ItemType.TASK, title="справка", topic="summary",
                                    start_at=datetime.combine(SUN + timedelta(days=1), time(), tzinfo=MSK),
                                    all_day=True, status=ItemStatus.ACTIVE))
    env.clock.set(datetime.combine(SUN, time(18), tzinfo=MSK))


async def test_the_sunday_draft_is_not_sent_in_board_and_the_numbers_are(env):
    await _week(env)
    await env.ctx.kv.set("plan_source", "board")
    assert await run_weekly(env.ctx) == (None, None)  # a quiet week: the next week is in the summary post
    first, draft = await run_weekly(env.ctx, Target(chat_id=CHAT, thread_id=90))  # an explicit target sends even then
    assert first is not None and draft is None
    text = env.tg.messages[first].text
    assert "закреп" not in text and "ПОНЕДЕЛЬНИК" not in text


@pytest.mark.nonprod(plan_source="pin")
async def test_pin_keeps_the_sunday_draft(env):
    await _week(env)
    first, draft = await run_weekly(env.ctx)
    assert draft is not None and "поправь свой закреп" in env.tg.messages[first].text


async def test_the_assistant_never_sends_him_to_a_pin_in_board(env):
    await env.ctx.kv.set("plan_source", "board")
    for on in (True, False):
        assert "закреп" not in await assistant.system_prompt(env.ctx, capture_on=on)
    assert "закреп" not in await assistant.not_done(env.ctx)
    await env.ctx.kv.set("plan_source", "pin")
    assert "закреплённое сообщение" in await assistant.system_prompt(env.ctx, capture_on=True)
    assert await assistant.not_done(env.ctx) == assistant.NOT_DONE


@pytest.mark.nonprod(plan_source="pin")
async def test_the_kept_toast_names_no_pin_in_board(env):
    assert await capture.kept_toast(env.ctx) == capture.KEPT_TOAST
    await env.ctx.kv.set("plan_source", "board")
    assert "закреп" not in await capture.kept_toast(env.ctx)


async def test_settings_warn_when_the_plan_is_shown_nowhere(env):
    answer = await settings_answer(env.ctx, "plan_source board")
    assert answer.startswith("plan_source = &quot;board&quot;") and "plan_board" not in answer
    answer = await settings_answer(env.ctx, "plan_board off")
    assert "⚠️" in answer and "План сейчас не видно нигде" in answer
    answer = await settings_answer(env.ctx, "plan_source pin")
    assert "⚠️" not in answer
