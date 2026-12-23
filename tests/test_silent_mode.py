"""Default mode for the owner: no approval cards, items tracked right away, one 👌 reaction per message."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.llm.base import LLMError
from planner.models import ItemStatus
from tests.fakes import CHAT, make_env, make_msg

MSK = ZoneInfo("Europe/Moscow")


@pytest.fixture
async def env(db, clock):
    e = await make_env(db, clock)
    return e


async def test_no_cards_items_active_and_one_reaction(env):
    items = await env.ctx.intake.handle_message(make_msg("рынок / купить скотч\nлаба 3"))
    assert [i.status for i in items] == [ItemStatus.ACTIVE] * 3
    assert env.tg.cards() == [] and env.tg.sent == []
    assert env.tg.reactions == [(1, "👌")]


async def test_deleting_a_line_closes_it_silently(env):
    lab, dz = await env.ctx.intake.handle_message(make_msg("лаба\nдз"))
    await env.ctx.intake.handle_edit(make_msg("лаба", edited=datetime(2026, 10, 16, 13, 0, tzinfo=MSK)))
    assert (await env.ctx.items.get(dz.id)).status == ItemStatus.DONE
    assert (await env.ctx.items.get(lab.id)).status == ItemStatus.ACTIVE
    assert env.tg.sent == []


async def test_added_line_in_edit_is_active_too(env):
    await env.ctx.intake.handle_message(make_msg("лаба"))
    await env.ctx.intake.handle_edit(make_msg("лаба\nдз", edited=datetime(2026, 10, 16, 13, 0, tzinfo=MSK)))
    statuses = {i.title: i.status for i in await env.ctx.items.by_source(CHAT, 1)}
    assert statuses == {"лаба": ItemStatus.ACTIVE, "дз": ItemStatus.ACTIVE}


async def test_llm_failure_is_marked_with_a_thinking_reaction(env):
    env.llm.fail = LLMError("down")
    await env.ctx.intake.handle_message(make_msg("лаба"))
    assert env.tg.reactions == [(1, "🤔")]


async def test_undo_still_works(env):
    (item,) = await env.ctx.intake.handle_message(make_msg("лаба"))
    await env.ctx.actions.undo()
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.DROPPED
