"""When the model cannot answer a guest (his day's or month's limit, dry pools, the provider down), his message is
kept as is, undated, with a receipt that says so — never lost."""

import pytest

from planner.llm.base import BudgetExceeded, PoolExhausted, ProviderUnavailable
from planner.models import ItemStatus
from tests.fakes import prod_guest_features
from tests.test_tenants import UID, dm, feed, live_pair


@pytest.mark.parametrize("error", [BudgetExceeded("day"), BudgetExceeded("month"), PoolExhausted("402"),
                                   ProviderUnavailable("503")])
async def test_his_deed_is_kept_as_is_when_the_model_is_out(db, clock, tmp_path, monkeypatch, error):
    from planner.services import assistant

    monkeypatch.setattr(assistant, "RETRY_PAUSE", 0)
    e = await live_pair(db, clock, tmp_path, owner_features=[], tenant_features=prod_guest_features())
    e.t.llm.fail = error
    try:
        await feed(e, dm(UID, "забрать посылку на почте", 5))
        (item,) = await e.t.items.by_source(UID, 5)
        assert item.title == "забрать посылку на почте" and item.start_at is None
        assert item.status in (ItemStatus.ACTIVE, ItemStatus.PROPOSED)
        text = e.session.sends()[-1].text
        assert "как есть" in text and "забрать посылку" in text and "/status" not in text
        assert all(m.chat_id == UID for m in e.session.sends())
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_a_question_is_not_recorded_when_the_model_is_out(db, clock, tmp_path):
    e = await live_pair(db, clock, tmp_path, owner_features=[], tenant_features=prod_guest_features())
    e.t.llm.fail = BudgetExceeded("day")
    try:
        await feed(e, dm(UID, "что у меня завтра?", 6))
        assert await e.t.items.by_source(UID, 6) == []
        assert "/status" not in e.session.sends()[-1].text
    finally:
        await e.t.db.close()
        await e.bot.session.close()
