"""What the owner gets when the model cannot answer his chat: his deed is
kept as is with «Не то», the receipt says it has no date and no reminders; a «напомни …» with a time said outright
is set by code; the words name the provider that is out. The deed is not lost and «напомни» does not get
«не понял, когда». The pattern is test_guest_down's."""

import pytest

from planner.features import load_features
from planner.llm.base import LLMError, PoolExhausted, ProviderUnavailable
from planner.services import assistant
from tests.fakes import CHAT
from tests.integration.harness import buttons

DOWNS = [ProviderUnavailable("anthropic status 529"), ProviderUnavailable("anthropic: timeout"),
         LLMError("anthropic status 400"), PoolExhausted("paid providers have no tokens left: ['anthropic']")]


async def an_owner(make_live, monkeypatch, provider="anthropic"):
    """His bot on LLM_ORDER=anthropic: the scripted provider goes by that name."""
    monkeypatch.setattr(assistant, "RETRY_PAUSE", 0)
    live = await make_live(features=load_features())
    live.llm.providers = {provider: live.llm.providers["gigachat"]}
    live.llm.paid_order = [provider]
    return live


@pytest.mark.parametrize("error", DOWNS, ids=["529", "timeout", "400", "credit"])
async def test_his_deed_is_kept_as_is_with_not_this(make_live, monkeypatch, error):
    live = await an_owner(make_live, monkeypatch)
    live.llm.fail = error
    mark = live.api.mark()
    sent = await live.say("купить хлеб завтра")
    (item,) = await live.ctx.items.by_source(CHAT, sent.message_id)
    assert item.title == "купить хлеб завтра" and item.meta.get("fallback")
    (receipt,) = [m for m in live.api.sends(since=mark) if "записал как есть" in m.text]
    assert "без напоминаний" in receipt.text and any(b.endswith(":undo") for b in buttons(receipt))
    assert not any("GigaChat" in t for t in live.api.texts(since=mark))  # the parse's notice too names Anthropic


@pytest.mark.parametrize("error", DOWNS, ids=["529", "timeout", "400", "credit"])
async def test_his_reminder_with_a_time_is_set_by_code(make_live, monkeypatch, error):
    live = await an_owner(make_live, monkeypatch)
    live.llm.fail = error
    mark = live.api.mark()
    await live.say("напомни завтра в 9 позвонить маме")
    rows = await live.ctx.db.fetchall("SELECT text, due_at FROM reminders")
    assert [(r["text"], r["due_at"]) for r in rows] == [("позвонить маме", "2026-10-17T09:00:00+03:00")]
    assert live.api.texts(since=mark) == ["⏰ ок, сб, 17 окт 09:00 — позвонить маме"]


async def test_an_empty_anthropic_balance_is_called_so(make_live, monkeypatch):
    live = await an_owner(make_live, monkeypatch)
    live.llm.fail = PoolExhausted("paid providers have no tokens left: ['anthropic']")
    mark = live.api.mark()
    await live.say("что у меня завтра?")
    (said,) = live.api.texts(since=mark)
    assert "Anthropic" in said and "GigaChat" not in said


async def test_empty_gigachat_pools_are_still_called_so(make_live, monkeypatch):
    live = await an_owner(make_live, monkeypatch, provider="gigachat")
    live.llm.fail = PoolExhausted("gigachat status 402: every token pool is empty")
    mark = live.api.mark()
    await live.say("что у меня завтра?")
    (said,) = live.api.texts(since=mark)
    assert "GigaChat" in said


async def test_a_model_that_hangs_keeps_his_deed_at_the_deadline_with_one_try(make_live, monkeypatch):
    """No second try after the deadline (75 + 3 + 75 s would outlive the deploy's GRACE)."""
    from planner.llm import base as llm_base
    from tests.test_llm_deadline import Hanging

    monkeypatch.setattr(llm_base, "CALL_DEADLINE", 0.2)
    live = await an_owner(make_live, monkeypatch)
    hanging = Hanging()
    live.llm.providers = {"anthropic": hanging}
    mark = live.api.mark()
    sent = await live.say("купить хлеб завтра")
    (item,) = await live.ctx.items.by_source(CHAT, sent.message_id)
    assert item.title == "купить хлеб завтра" and item.meta.get("fallback")
    assert any("записал как есть" in m.text for m in live.api.sends(since=mark))
    assert hanging.calls == 1
