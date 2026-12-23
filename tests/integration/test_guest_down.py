"""What a guest gets when the model cannot answer his chat:
his message is kept as is, and nothing is paid for a call that cannot succeed.

A guest is built with the production features of a guest (test_guest_edges.guest_live): his own base, his own
scripted model; the owner's model is never asked."""

import pytest

from planner.features import load_features
from planner.llm.base import PoolExhausted, ProviderUnavailable
from planner.models import ItemStatus
from planner.services import assistant
from tests.integration.harness import buttons, news
from tests.integration.test_guest_edges import UID, admit, guest_live, say_as

# The provider down: the reason and «чуть позже» (a limit says its own: test_scenario_limits)
EDIT_DOWN = ("Правку не разобрал — модель сейчас не отвечает. Пункт прежний: поправь сообщение чуть позже или ответь "
             "на квитанцию датой или временем.")
REPLY_DOWN = "Не разобрал ответ — модель сейчас не отвечает. Попробуй чуть позже."


async def a_guest(make_live, tmp_path, monkeypatch):
    monkeypatch.setattr(assistant, "RETRY_PAUSE", 0)
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    return live, guest, live.guest_gpt[UID]


@pytest.mark.parametrize("error, asked", [(ProviderUnavailable("503"), ["assistant", "assistant"]),
                                          (PoolExhausted("402"), ["assistant"])])
async def test_down_no_second_call(make_live, tmp_path, monkeypatch, error, asked):
    """The provider is down: the assistant's own try (and its one retry) is all the model hears of the message.
    The parse, which would fail the same way and wait out the same timeout, is not asked: the item and the receipt
    are the parse's own fallback, as when it fails."""
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    gpt.llm.fail = error
    before = len(gpt.llm.calls)
    mark = live.api.mark()
    sent = await say_as(live, UID, "забрать посылку на почте")

    assert gpt.asked()[before:] == asked and len(gpt.llm.requests) == len(asked)
    assert live.gpt.asked() == []  # the owner's model is not his
    (item,) = await guest.items.by_source(UID, sent.message_id)
    assert item.title == "забрать посылку на почте" and item.start_at is None
    assert item.status in (ItemStatus.ACTIVE, ItemStatus.PROPOSED) and item.meta.get("fallback")
    (receipt,) = live.api.sends(chat=UID, since=mark)
    assert "записал как есть" in receipt.text and "забрать посылку" in receipt.text
    assert any(b.endswith(":undo") for b in buttons(receipt))


async def test_budget_no_network_call(make_live, tmp_path, monkeypatch):
    """A limit refuses the parse before the provider is reached, so it needs no skipping: the item is the same."""
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    gpt.llm.paid_today = gpt.llm.paid_daily_limit  # the day's calls are all spent
    mark = live.api.mark()
    sent = await say_as(live, UID, "забрать посылку на почте")

    assert gpt.llm.requests == []  # neither the assistant's call nor the parse's reached the provider
    (item,) = await guest.items.by_source(UID, sent.message_id)
    assert item.title == "забрать посылку на почте" and item.meta.get("fallback")
    assert "записал как есть" in live.api.texts(chat=UID, since=mark)[-1]


# --- «напомни …» when the model cannot read it --------------------------------------------------------------


async def reminders_of(guest) -> list[tuple[str, str]]:
    rows = await guest.db.fetchall("SELECT text, due_at FROM reminders WHERE sent = 0 ORDER BY id")
    return [(r["text"], r["due_at"]) for r in rows]


async def test_reminder_on_limit(make_live, tmp_path, monkeypatch):
    """His day's limit is spent: a time said outright is read by code and the reminder is set as usual; a time the
    code cannot read keeps the whole message as is, and says so; a question is not kept."""
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    gpt.llm.paid_today = gpt.llm.paid_daily_limit
    mark = live.api.mark()
    await say_as(live, UID, "напомни завтра в 9 позвонить маме")
    assert gpt.llm.requests == [] and await reminders_of(guest) == [("позвонить маме", "2026-10-17T09:00:00+03:00")]
    (confirm,) = live.api.sends(chat=UID, since=mark)
    assert confirm.text == "⏰ ок, сб, 17 окт 09:00 — позвонить маме" and buttons(confirm) == ["rm:x:1"]
    assert await guest.items.open_items() == []  # a reminder, not a plan item

    mark = live.api.mark()
    sent = await say_as(live, UID, "напомни как-нибудь потом отдать долг")
    (receipt,) = live.api.sends(chat=UID, since=mark)
    assert receipt.text.startswith("Время не разобрал — на сегодня лимит модели всё; записал как есть\n")
    assert any(b.endswith(":undo") for b in buttons(receipt))
    (item,) = await guest.items.by_source(UID, sent.message_id)
    assert item.title == "напомни как-нибудь потом отдать долг" and item.start_at is None
    assert len(await reminders_of(guest)) == 1

    mark = live.api.mark()
    sent = await say_as(live, UID, "напомни, что у меня завтра в 9?")
    (said,) = live.api.sends(chat=UID, since=mark)
    assert "ответить сейчас не могу" in said.text and "записал" not in said.text
    assert await guest.items.by_source(UID, sent.message_id) == [] and len(await reminders_of(guest)) == 1


async def test_reminder_on_model_down(make_live, tmp_path, monkeypatch):
    """The provider is down: the same, and the message kept as is does not cost a second call that cannot succeed."""
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    gpt.llm.fail = ProviderUnavailable("503")
    before = len(gpt.llm.calls)
    mark = live.api.mark()
    await say_as(live, UID, "напомни в 18 позвонить маме")
    await say_as(live, UID, "напомни через 2 часа выключить духовку")
    assert await reminders_of(guest) == [("позвонить маме", "2026-10-16T18:00:00+03:00"),
                                         ("выключить духовку", "2026-10-16T14:00:00+03:00")]
    assert [m.text for m in live.api.sends(chat=UID, since=mark)] == [
        "⏰ ок, пт, 16 окт 18:00 — позвонить маме", "⏰ ок, пт, 16 окт 14:00 — выключить духовку"]
    assert gpt.asked()[before:] == ["reminder", "reminder"]  # the read failed; the code did the rest

    mark = live.api.mark()
    sent = await say_as(live, UID, "напомни про лабу как-нибудь потом")
    (receipt,) = live.api.sends(chat=UID, since=mark)
    assert receipt.text.startswith("Время не разобрал — модель сейчас не отвечает; записал как есть\n")
    assert any(b.endswith(":undo") for b in buttons(receipt))
    (item,) = await guest.items.by_source(UID, sent.message_id)
    assert item.title == "напомни про лабу как-нибудь потом" and item.meta.get("fallback")
    assert gpt.asked()[before:] == ["reminder"] * 3 and len(await reminders_of(guest)) == 2  # no parse call


async def test_the_owners_reminder_on_limit_falls_back_to_the_code_too(make_live):
    """The owner's reminder falls back to the code as a guest's does."""
    live = await make_live(features=load_features())
    live.llm.paid_today = live.llm.paid_daily_limit
    await live.say("напомни завтра в 9 позвонить маме")
    assert live.api.texts() == ["⏰ ок, сб, 17 окт 09:00 — позвонить маме"]
    assert len(await live.ctx.db.fetchall("SELECT id FROM reminders")) == 1


# --- an edit of a message already in his plan, and a reply to its receipt, while the model is out -------------


async def test_edit_while_down(make_live, tmp_path, monkeypatch):
    """He edits a message that is already in his plan while the model is out: the item stays, and he is told once
    for that message that the edit was not read and how to change the item instead (a reply to the receipt)."""
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    gpt.on("assistant", news("купить хлеб", topic="private"))
    sent = await say_as(live, UID, "купить хлеб")
    (item,) = await guest.items.by_source(UID, sent.message_id)
    assert item.title == "купить хлеб"

    gpt.llm.fail = ProviderUnavailable("503")
    mark = live.api.mark()
    edited = await live.edit(sent, "купить хлеб и молоко")
    (told,) = live.api.sends(since=mark)
    assert told.chat_id == UID and told.text == EDIT_DOWN
    assert told.reply_parameters is not None and told.reply_parameters.message_id == sent.message_id
    assert live.api.edits(since=mark) == []  # the receipt is as it was
    (item,) = await guest.items.by_source(UID, sent.message_id)
    assert item.title == "купить хлеб" and item.is_open

    # a second edit of the same message: not told again; another message's edit is told
    mark = live.api.mark()
    await live.edit(edited, "купить хлеб и сыр")
    assert live.api.sends(since=mark) == []
    gpt.llm.fail = None
    gpt.on("assistant", news("купить сыр", topic="private"))
    other = await say_as(live, UID, "купить сыр")
    gpt.llm.fail = ProviderUnavailable("503")
    mark = live.api.mark()
    await live.edit(other, "купить сыр и масло")
    assert live.api.texts(chat=UID, since=mark) == [EDIT_DOWN]


async def test_the_owners_edit_while_down_is_as_it_was(make_live):
    """The owner's edit of news in «бот» with the model out is ignored without a word, as before."""
    live = await make_live(features=load_features())
    live.gpt.on("assistant", news("купить хлеб"))
    sent = await live.say("купить хлеб")
    live.llm.fail = ProviderUnavailable("503")
    mark = live.api.mark()
    await live.edit(sent, "купить хлеб и молоко")
    assert live.api.sends(since=mark) == [] and live.api.edits(since=mark) == []
    assert [i.title for i in await live.ctx.items.by_source(live.ctx.owner.chat_id, sent.message_id)] == ["купить хлеб"]


async def test_receipt_reply_while_down(make_live, tmp_path, monkeypatch):
    """A reply under a receipt that is no date, topic or subject needs the model. While it is out he is told so,
    and the reply is not recorded as a new deed; a date still works (code), and a reply under something that is
    no receipt is kept as is like any message."""
    live, guest, gpt = await a_guest(make_live, tmp_path, monkeypatch)
    gpt.on("assistant", news("купить хлеб", topic="private"))
    mark = live.api.mark()
    sent = await say_as(live, UID, "купить хлеб")
    receipt = live.api.msg_id(live.api.sends(chat=UID, since=mark)[-1])
    (bread,) = await guest.items.by_source(UID, sent.message_id)

    gpt.llm.fail = ProviderUnavailable("503")
    for n, text in enumerate(["и ещё молока", "поменяй на послезавтра вечером", "а это срочно?"], start=700):
        mark = live.api.mark()
        reply = await say_as(live, UID, text, reply_to=receipt, msg_id=n)
        (told,) = live.api.sends(chat=UID, since=mark)
        assert told.text == REPLY_DOWN, text
        assert told.reply_parameters is not None and told.reply_parameters.message_id == reply.message_id
        assert await guest.items.by_source(UID, n) == []
    assert [i.title for i in await guest.items.open_items()] == ["купить хлеб"]

    # a date is code: the receipt's item is dated, the model is not asked
    asked = len(gpt.llm.calls)
    mark = live.api.mark()
    await say_as(live, UID, "пт", reply_to=receipt)
    assert len(gpt.llm.calls) == asked and REPLY_DOWN not in live.api.texts(chat=UID, since=mark)
    dated = await guest.items.get(bread.id)
    assert dated is not None and dated.start_at is not None

    # under a message that is no receipt of his: kept as is, like any message while the model is out
    mark = live.api.mark()
    sent = await say_as(live, UID, "забрать посылку", reply_to=9999)
    assert "записал как есть" in live.api.texts(chat=UID, since=mark)[-1]
    assert [i.title for i in await guest.items.by_source(UID, sent.message_id)] == ["забрать посылку"]
