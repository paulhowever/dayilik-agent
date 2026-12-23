"""«✅ Да» / «✖ Нет» (`ia:` buttons) pressed as the owner presses them: a callback through the production dispatcher
under the message as Telegram holds it (its HTML and whole keyboard). A test that calls chat_actions.resolve directly
never runs the handler: the edit with the result, which buttons go, when the press is answered."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType
from tests.integration.harness import CHAT, labels, news, plain, says

MSK = ZoneInfo("Europe/Moscow")
THEORY = {"теори": {"type": "task", "title": "прочитать теорию Museum", "date": "2026-10-13"}}


async def on_tuesday(make_live):
    live = await make_live()
    live.clock.set(datetime(2026, 10, 13, 11, 0, tzinfo=MSK))
    return live


async def _klk(live, *, title="клк по вч гему", day=20, stage="do"):
    (item,) = await live.ctx.actions.propose([Item(
        type=ItemType.EVENT, title=title, topic="itmo", stage=stage, status=ItemStatus.ACTIVE,
        start_at=datetime(2026, 10, day, 12, 0, tzinfo=MSK))])
    return item


def _day(live, item):
    return live.clock.local(item.start_at).date() if item.start_at else None


async def test_yes_edits_the_proposal_with_the_result_and_takes_its_buttons(make_live):
    live = await on_tuesday(make_live)
    klk = await _klk(live)
    live.gpt.strict("assistant", says("Предлагаю перенести.", action="move", action_arg="на 27.10: клк"))
    async with live.step():
        await live.say("клк перенесли на 27.10")
    proposal = live.last_send()
    assert labels(proposal.reply_markup) == ["✅ Да", "✖ Нет"]
    mark = live.api.mark()
    async with live.step():
        await live.press_label("✅ Да")
    (edit,) = live.api.edits(since=mark)
    assert edit.message_id == live.api.msg_id(proposal)
    assert edit.text == f"{proposal.text}\n✅ <i>перенёс: на вт, 27 окт</i>"  # his HTML kept, the result under it
    assert edit.reply_markup is None
    assert live.api.answers(since=mark) == [None] and live.api.sends(since=mark) == []
    assert _day(live, await live.ctx.items.get(klk.id)) == date(2026, 10, 27)


async def test_no_changes_nothing_and_says_so_in_place(make_live):
    live = await on_tuesday(make_live)
    klk = await _klk(live)
    live.gpt.strict("assistant", says("Предлагаю перенести.", action="move", action_arg="на 27.10: клк"))
    await live.say("клк перенесли на 27.10")
    proposal = live.last_send()
    mark = live.api.mark()
    async with live.step() as step:
        await live.press_label("✖ Нет")
    assert step.seen == [f"✎ {plain(proposal.text)}\nок, ничего не меняю"] and not step.diff
    assert live.api.edits(since=mark)[0].reply_markup is None
    assert _day(live, await live.ctx.items.get(klk.id)) == date(2026, 10, 20)
    with pytest.raises(AssertionError, match="no button «✅ Да» on screen"):  # its buttons are gone
        await live.press_label("✅ Да", under=proposal)


async def test_a_move_button_under_a_receipt_goes_alone_and_not_this_stays(make_live):
    """«➡️ «…» в itmo» under a receipt whose news matched an item of work: pressed, the item moves and only that
    button goes — «Не то» still undoes the new line."""
    live = await on_tuesday(make_live)
    live.llm.rules = dict(THEORY)
    live.gpt.on("assistant", news("прочитать теорию для дз Museum сегодня"))
    first = await live.say("закинь таску: прочитать теорию для дз музея")
    (theory,) = await live.ctx.items.by_source(CHAT, first.message_id)
    await live.ctx.actions.move(theory.id, topic="work")
    live.gpt.strict("assistant", news("прочитать теорию для дз Museum сегодня\nкупить тетрадь", topic="itmo"))
    async with live.step():
        second = await live.say("в itmo: теория и тетрадь")
    receipt = live.last_send()
    assert labels(receipt.reply_markup)[0] == "✖ Не то" and labels(receipt.reply_markup)[1].startswith("➡️")
    mark = live.api.mark()
    async with live.step():
        await live.press_label("➡️")
    (edit,) = live.api.edits(since=mark)
    assert edit.text.endswith("✅ <i>перенёс: в itmo</i>") and labels(edit.reply_markup) == ["✖ Не то"]
    assert (await live.ctx.items.get(theory.id)).topic == "itmo"
    async with live.step():
        await live.press_label("✖ Не то")
    (notebook,) = await live.ctx.items.by_source(CHAT, second.message_id)
    assert notebook.status == ItemStatus.DROPPED


async def _move(live):
    item = await _klk(live)
    live.gpt.strict("assistant", says("Предлагаю перенести.", action="move", action_arg="на 27.10: клк"))
    await live.say("клк перенесли на 27.10")
    return item


async def _done(live):
    item = await _klk(live, stage=None)
    live.gpt.strict("assistant", says("Предлагаю закрыть.", action="done", action_arg="клк вч гем"))
    await live.say("сдал клк по вч гему")
    return item


async def _drop(live):
    item = await _klk(live)
    live.gpt.strict("assistant", says("Предлагаю убрать.", action="drop", action_arg="клк по вч гему"))
    await live.say("удали клк по вч гему")
    return item


@pytest.mark.parametrize("propose", [_move, _done, _drop], ids=["move", "done", "drop"])
async def test_yes_is_answered_before_the_calendar_is_reached(make_live, propose):
    """Telegram drops a callback answered late (the spinner hangs, the answer fails after the item was written);
    «Не то» and «📌 В план» already answer first (bot/handlers_messages.on_capture_button)."""
    live = await on_tuesday(make_live)
    await propose(live)
    port = live.ctx.calendar_port
    answered_at_sync: list[int] = []
    put, delete = port.put, port.delete

    async def put_seen(uid, ics, calendar=None):
        answered_at_sync.append(len(live.api.answers()))
        await put(uid, ics, calendar)

    async def delete_seen(uid, calendar=None):
        answered_at_sync.append(len(live.api.answers()))
        await delete(uid, calendar)

    port.put, port.delete = put_seen, delete_seen
    async with live.step():
        await live.press_label("✅ Да")
    assert answered_at_sync, "the «Да» never reached the calendar"
    assert all(n == 1 for n in answered_at_sync), "the calendar was reached before the press was answered"
