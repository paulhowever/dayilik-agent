"""The importance level through the production dispatcher: the receipt shows
the level, a reply «важно / не горит / обычное» sets it by code (no model), /undo takes it back; a guest the same,
in his own base."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from planner.features import load_features
from tests.integration.harness import CHAT, news, plain
from tests.integration.test_guest_edges import UID, admit, guest_live, say_as

MSK = ZoneInfo("Europe/Moscow")


async def _recorded(live, line: str, rule: str, title: str):
    live.clock.set(datetime(2026, 10, 13, 11, 0, tzinfo=MSK))
    live.llm.rules = {rule: {"type": "deadline", "title": title, "date": "2026-10-16"}}
    live.gpt.strict("assistant", news(line))
    msg = await live.say(line)
    (item,) = await live.ctx.items.by_source(CHAT, msg.message_id)
    return item, live.last_send()


async def test_the_receipt_shows_high_and_a_reply_sets_low_and_undo_takes_it_back(make_live):
    live = await make_live()
    item, receipt = await _recorded(live, "важно: отчёт до пт", "отчёт", "отчёт")
    assert item.meta.get("importance") == "high"
    assert plain(receipt.text).startswith("📌 ! отчёт · до пт 16.10"), receipt.text

    mark = live.api.mark()
    await live.say("не горит", reply_to=receipt)
    assert (await live.ctx.items.get(item.id)).meta.get("importance") == "low"
    assert not live.gpt.problems(), live.gpt.problems()  # read by code: the model was not asked
    assert any("не горит" in line for line in live.api.seen(since=mark)), live.api.seen(since=mark)

    await live.say("/undo")
    assert (await live.ctx.items.get(item.id)).meta.get("importance") == "high"


async def test_a_reply_ordinary_takes_the_key_off_and_undo_puts_it_back(make_live):
    live = await make_live()
    item, receipt = await _recorded(live, "купить батарейки до пт", "батарейки", "купить батарейки")
    assert "importance" not in item.meta
    await live.say("не горит", reply_to=receipt)
    assert (await live.ctx.items.get(item.id)).meta.get("importance") == "low"
    await live.say("/undo")
    assert "importance" not in (await live.ctx.items.get(item.id)).meta
    await live.say("важно", reply_to=receipt)
    await live.say("обычное", reply_to=receipt)
    assert "importance" not in (await live.ctx.items.get(item.id)).meta
    assert not live.gpt.problems(), live.gpt.problems()


async def test_a_guest_gets_the_same_in_his_own_base(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    gpt = live.guest_gpt[UID]
    gpt.llm.rules = {"коллок": {"type": "event", "title": "коллок по матану", "date": "2026-10-14"}}
    gpt.on("assistant", news("коллок по матану завтра, важно"))
    await say_as(live, UID, "коллок по матану завтра, важно")
    (item,) = [i for i in await guest.items.open_items() if "коллок" in i.title]
    assert item.meta.get("importance") == "high" and item.title == "коллок по матану"
    receipt = live.last_send()
    assert "! коллок по матану" in plain(receipt.text), receipt.text
    await say_as(live, UID, "не горит", reply_to=receipt)
    assert (await guest.items.get(item.id)).meta.get("importance") == "low"
    assert not [i for i in await live.ctx.items.open_items() if "коллок" in i.title]


async def test_a_note_gets_no_level_from_a_reply(make_live):
    live = await make_live()
    live.clock.set(datetime(2026, 10, 13, 11, 0, tzinfo=MSK))
    live.gpt.strict("assistant", news("идея: бот для зала", topic="it"))
    msg = await live.say("идея: бот для зала")
    (item,) = await live.ctx.items.by_source(CHAT, msg.message_id)
    assert item.type.value == "note"
    receipt = live.last_send()
    mark = live.api.mark()
    await live.say("важно", reply_to=receipt)
    assert "importance" not in (await live.ctx.items.get(item.id)).meta
    assert any("заметк" in line for line in live.api.seen(since=mark)), live.api.seen(since=mark)
