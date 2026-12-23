"""summary is only read by the owner: with the plan on the board, the bot
ignores whatever he writes there — a line, an edit, a command — like the topics it does not read; itmo stays input."""

import pytest

from planner.features.board import BoardFeature
from tests.integration.harness import BOT_THREAD, ITMO, SUMMARY


async def board_live(make_live):
    live = await make_live(features=[BoardFeature(delay=None)])
    live.gpt.llm.rules = {"воду": {"type": "task", "date": "2026-10-16"}}
    return live


async def test_his_message_edit_and_command_in_summary_get_nothing(make_live):
    live = await board_live(make_live)
    mark = live.api.mark()
    line = await live.say("купить воду", thread=SUMMARY)
    await live.edit(line, "купить воду и хлеб")
    await live.say("/settings", thread=SUMMARY)
    await live.say("/foo", thread=SUMMARY)
    assert live.api.calls[mark:] == [] and live.gpt.asked() == []
    assert await live.ctx.items.open_items() == []


async def test_his_message_in_itmo_is_still_input(make_live):
    live = await board_live(make_live)
    mark = live.api.mark()
    await live.say("/settings", thread=ITMO)
    (answer,) = live.api.sends(since=mark)
    assert answer.message_thread_id == BOT_THREAD  # answered in «бот», as before


@pytest.mark.nonprod(plan_source="pin")
async def test_with_the_pinned_plan_summary_is_read_as_before(make_live):
    live = await board_live(make_live)
    plan = await live.say("пятница\nкупить воду", thread=SUMMARY)
    await live.pin(plan)
    assert {i.title for i in await live.ctx.items.open_items()} == {"купить воду"}
