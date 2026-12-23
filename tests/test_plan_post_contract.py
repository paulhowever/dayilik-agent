"""Contract: an outside panel of the owner parses the «today» block of the plan post."""
import re

import pytest

from planner.features.board import BoardFeature
from planner.models import ItemType
from tests.fakes import make_env
from tests.test_board import at, in_thread, item, put


@pytest.fixture
async def env(db, clock):
    board = BoardFeature(delay=None)
    e = await make_env(db, clock, features=[board])
    e.board = board
    return e


async def test_the_today_block_keeps_the_format_the_loom_panel_parses(env):
    await put(env, [
        item("созвон", type=ItemType.EVENT, start=at(16, 15)),  # today, timed
        item("купить воду", start=at(16)),  # today, untimed
        item("занести справку", start=at(14)),  # overdue
        item("завтрашнее дело", start=at(17)),
        item("обновить анкету"),  # undated
    ])
    await env.board.refresh_job(env.ctx)
    lines = in_thread(env, 10)[0].text.splitlines()
    heads = [n for n, s in enumerate(lines) if s.endswith("· сегодня")]
    assert len(heads) == 1  # the line that opens today's block
    block = []
    for s in lines[heads[0] + 1:]:
        if s.startswith("<b>") or not s:  # the next day heading, «Позже», «Без даты»; a blank line ends it too
            break
        block.append(s)
    assert all(re.match(r"• (\d\d:\d\d )?\S", s) for s in block)  # «• ЧЧ:ММ название» or «• название»
    assert len(block) == 3 and sum("⚠️" in s for s in block) == 1  # the overdue one only
    assert any(re.match(r"• 15:00 ", s) for s in block)
    text = "\n".join(block)
    assert "завтрашнее дело" not in text and "обновить анкету" not in text
