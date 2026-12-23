"""A reply to a receipt (services/capture_edits.on_reply), every grammar it reads × the item's state, each step under
the claim contract: a day, a time, a day and a time, «отмена», a topic, a subject,
«без даты» × it changes the item / the item is already so / the item left the plan since. The middle column must not
redraw the same receipt («в itmo» on an item in itmo) and look like it worked. A reply the code
reads never reaches the model (the script is strict)."""

from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType
from tests.integration import claims
from tests.integration.harness import CHAT, news, says

MSK = ZoneInfo("Europe/Moscow")


def _when(live, item):
    return f"{live.clock.local(item.start_at):%d.%m %H:%M}" if item.start_at else None


# reply → what the item is after it: (start «dd.mm HH:MM» or None, topic, status, subject); «отмена» drops it
REPLIES = {
    "a day": ("пн", ("19.10 00:00", "summary", ItemStatus.ACTIVE, None)),
    "a time": ("18:30", ("14.10 18:30", "summary", ItemStatus.ACTIVE, None)),
    "a day and a time": ("пн 18:30", ("19.10 18:30", "summary", ItemStatus.ACTIVE, None)),
    "cancel": ("отмена", ("14.10 00:00", "summary", ItemStatus.DROPPED, None)),
    "a topic": ("в itmo", ("14.10 00:00", "itmo", ItemStatus.ACTIVE, None)),
    "a subject": ("это по общему языкознанию", ("14.10 00:00", "itmo", ItemStatus.ACTIVE, "Общее языкознание")),
    "undated": ("без даты", (None, "summary", ItemStatus.ACTIVE, None)),
}


async def _world(make_live):
    """«купить хлеб завтра» recorded in summary with its receipt; his classes include «Общее
    обучение» (a my.itmo lesson ahead), so the subject reply has a subject to name."""
    live = await make_live()
    live.clock.set(datetime(2026, 10, 13, 11, 0, tzinfo=MSK))
    await live.ctx.items.insert(Item(type=ItemType.EVENT, title="Общее языкознание (лекция)", topic="itmo",
                                     status=ItemStatus.ACTIVE, start_at=datetime(2026, 10, 15, 10, tzinfo=MSK),
                                     meta={"source": "myitmo:1:2026-10-15"}))
    live.llm.rules = {"хлеб": {"type": "task", "title": "купить хлеб", "date": "2026-10-14"}}
    live.gpt.strict("assistant", news("купить хлеб завтра"))
    msg = await live.say("купить хлеб завтра")
    (item,) = await live.ctx.items.by_source(CHAT, msg.message_id)
    return live, item, live.last_send()


def _state(live, item):
    return (_when(live, item), item.topic, item.status, item.subject)


@pytest.mark.parametrize("case", list(REPLIES))
async def test_a_reply_changes_its_item_and_says_so(make_live, case):
    live, item, receipt = await _world(make_live)
    reply, wanted = REPLIES[case]
    async with live.step() as step:
        await live.say(reply, reply_to=receipt)
    assert _state(live, await live.ctx.items.get(item.id)) == wanted
    assert any(claims.classify(line) == claims.CHANGE for s in step.shown for line in s.new)


@pytest.mark.parametrize("case", list(REPLIES))
async def test_a_reply_the_item_already_is_says_so_and_changes_nothing(make_live, case):
    live, item, receipt = await _world(make_live)
    reply, _ = REPLIES[case]
    if case == "cancel":  # undone: the receipt is no more, a reply to it is a question for the model
        live.gpt.strict("assistant", says("Хорошо."))
    await live.say(reply, reply_to=receipt)
    was = _state(live, await live.ctx.items.get(item.id))
    if case == "cancel":
        live.gpt.strict("assistant", says("Хорошо."))
    async with live.step() as step:
        await live.say(reply, reply_to=receipt)
    assert _state(live, await live.ctx.items.get(item.id)) == was and not step.diff
    if case != "cancel":
        assert any(claims.classify(line) == claims.NOOP for s in step.shown for line in s.new), step.seen


@pytest.mark.parametrize("case", list(REPLIES))
async def test_a_reply_to_the_receipt_of_an_item_taken_off_the_plan_says_it_is_gone(make_live, case):
    live, item, receipt = await _world(make_live)
    await live.ctx.actions.drop(item.id)  # «удали хлеб» and «Да» since
    async with live.step() as step:
        await live.say(REPLIES[case][0], reply_to=receipt)
    assert (await live.ctx.items.get(item.id)).status == ItemStatus.DROPPED and not step.diff
    assert any(re.search(r"убра|удал|нет в плане", s.text, re.I) for s in step.shown), step.seen
