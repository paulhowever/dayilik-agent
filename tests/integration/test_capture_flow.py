"""News written to «бот» becomes a plan item with a receipt; «Не то» and replies to the receipt.

The receipt text and the reply words live in the constants below, so a changed wording is one edit here."""

from datetime import date

from planner.models import ItemStatus
from planner.services import assistant, capture
from tests.integration.harness import BOT_THREAD, CHAT, PLAN_THREADS, buttons, has_card, news, says

RECEIPT = "📌 купить хлеб · summary"
MOVED = "📌 купить хлеб · пн 19.10 · summary"


async def test_news_in_bot_is_an_item_and_a_receipt_and_not_this_takes_it_back(make_live):
    live = await make_live()
    live.gpt.on("assistant", news("купить хлеб"))
    msg = await live.say("надо купить хлеб")

    (item,) = await live.ctx.items.by_source(CHAT, msg.message_id)
    assert (item.title, item.topic, item.status) == ("купить хлеб", "summary", ItemStatus.ACTIVE)
    (receipt,) = live.api.sends()
    assert receipt.text == RECEIPT and receipt.message_thread_id == BOT_THREAD
    assert receipt.reply_parameters.message_id == msg.message_id
    (undo,) = buttons(receipt)
    assert undo.startswith("cap:") and undo.endswith(":undo")
    assert (msg.message_id, "👌") in live.api.reactions()
    assert not has_card(live.api) and live.api.in_threads(PLAN_THREADS) == []

    mark = live.api.mark()
    await live.press(undo, under=live.api.msg_id(receipt), text=receipt.text)
    assert (await live.ctx.items.get(item.id)).status == ItemStatus.DROPPED
    (edit,) = live.api.edits(since=mark)
    assert edit.text == capture.UNDONE and edit.message_id == live.api.msg_id(receipt)
    assert live.api.answers(since=mark) == [None]
    assert live.api.sends(since=mark) == []


async def test_a_date_reply_moves_the_item_and_cancel_rolls_it_back(make_live):
    live = await make_live()
    live.gpt.on("assistant", news("купить хлеб"))
    msg = await live.say("купить хлеб")
    receipt = live.last_send()
    receipt_id = live.api.msg_id(receipt)
    (item,) = await live.ctx.items.by_source(CHAT, msg.message_id)

    mark = live.api.mark()
    await live.say("пн", reply_to=receipt_id)
    moved = await live.ctx.items.get(item.id)
    assert live.ctx.clock.local(moved.start_at).date() == date(2026, 10, 19)
    (edit,) = live.api.edits(since=mark)
    assert edit.message_id == receipt_id and edit.text == MOVED
    assert live.api.sends(since=mark) == []  # the edited receipt is the only answer
    assert live.gpt.asked().count("assistant") == 1  # the reply never reached the chat model

    mark = live.api.mark()
    await live.say("18:30", reply_to=receipt_id)
    timed = await live.ctx.items.get(item.id)
    assert live.ctx.clock.local(timed.start_at).strftime("%d.%m %H:%M") == "19.10 18:30"
    assert "18:30" in live.api.edits(since=mark)[-1].text

    mark = live.api.mark()
    await live.say("отмена", reply_to=receipt_id)
    assert (await live.ctx.items.get(item.id)).status == ItemStatus.DROPPED
    assert [e.text for e in live.api.edits(since=mark)] == [capture.UNDONE]
    assert live.api.texts(since=mark) == ["↩️ откатил"]
    assert live.gpt.asked().count("assistant") == 1


async def test_edit_the_summary_in_reply_to_a_receipt_never_gets_done(make_live):
    """«отредачь саммари» in reply to a receipt must not reach the chat model, whose «Готово, отредачил» would claim
    an edit the bot never does (it never edits his summary)."""
    live = await make_live()
    live.gpt.on("assistant", news("купить хлеб"), says("Готово, отредачил саммари: хлеб теперь в понедельник."))
    await live.say("купить хлеб")
    receipt_id = live.api.msg_id(live.last_send())

    mark = live.api.mark()
    await live.say("отредачь саммари, перенеси хлеб на понедельник", reply_to=receipt_id)
    said = live.api.texts(since=mark)
    assert said and not any(assistant.claims_deed(t) for t in said)
    assert not any("отредачил" in t.lower() or "готово" in t.lower() for t in said)
    assert live.api.in_threads(PLAN_THREADS) == []
    assert live.api.edits(since=mark) == []  # neither the receipt nor his summary was touched
