"""links feature: fam birthdays and wishlist, old notes in me."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.features.links import LinksFeature, fam
from planner.features.links.handlers import button
from planner.models import Item, ItemStatus, ItemType
from tests.fakes import CHAT, make_env, wired
from tests.test_capture import BOT, news, send
from tests.test_feat_links_work import edit

MSK = ZoneInfo("Europe/Moscow")


@pytest.fixture
async def env(db, clock):
    return await make_env(db, clock, features=[LinksFeature()])


@pytest.fixture
async def via_bot(db, clock, tmp_path):
    """The owner's way into fam: news written to «бот», which capture files into fam (the bot does not
    read the topic itself). The production dispatcher."""
    e = await make_env(db, clock, features=[LinksFeature()], data_dir=str(tmp_path))
    await e.ctx.topics.upsert(BOT, "бот")
    async with wired(e):
        yield e


# --- fam ------------------------------------------------------------------------------


async def test_birthday_becomes_yearly_event_with_two_week_reminder(via_bot):
    env = via_bot
    env.llm.rules = {"др": {"type": "task", "date": "2026-12-06"}, "дрель": {"type": "task", "date": "2026-12-07"}}
    env.llm.responses["assistant"] = news(topic="fam", lines="др Коли 6.12")
    await send(env, "у Коли др 6.12", msg_id=1)
    env.llm.responses["assistant"] = news(topic="fam", lines="дрель вернуть")
    await send(env, "верни дрель", msg_id=2)
    (bday,) = await env.ctx.items.by_source(CHAT, 1)
    (drill,) = await env.ctx.items.by_source(CHAT, 2)

    item = await env.ctx.items.get(bday.id)
    assert (item.type, item.topic, item.all_day) == (ItemType.EVENT, "fam", True)
    assert item.status == ItemStatus.ACTIVE
    assert item.meta["rrule"] == "FREQ=YEARLY" and item.meta["alarms"] == fam.BIRTHDAY_ALARMS
    assert "rrule" not in (await env.ctx.items.get(drill.id)).meta  # word boundary: «дрель» is not «др»

    ics = env.cal.events[(await env.ctx.items.get(bday.id)).calendar_uid]
    assert "RRULE:FREQ=YEARLY" in ics and "DTSTART;VALUE=DATE:20261206" in ics
    assert "TRIGGER:-P13DT15H" in ics and "TRIGGER:PT9H" in ics  # 09:00 two weeks before, 09:00 on the day
    journal = await env.ctx.journal.for_item(bday.id)
    # converted once, no loop (the owner's silent mode creates it active)
    assert [e.action for e in journal] == ["create", "birthday"]


async def test_birthday_needs_a_date_and_fam_topic(env):
    (no_date,) = await env.ctx.actions.propose([Item(type=ItemType.TASK, title="день рождения Коли", topic="fam")])
    (other,) = await env.ctx.actions.propose([Item(type=ItemType.TASK, title="birthday party", topic="work",
                                                   start_at=datetime(2026, 11, 1, tzinfo=MSK))])
    assert "rrule" not in (await env.ctx.items.get(no_date.id)).meta
    assert "rrule" not in (await env.ctx.items.get(other.id)).meta
    await env.ctx.actions.update(no_date.id, start_at=datetime(2026, 12, 3, tzinfo=MSK))  # date added later
    assert (await env.ctx.items.get(no_date.id)).meta["rrule"] == "FREQ=YEARLY"


async def test_and_others_is_not_a_birthday(env):
    (chores,) = await env.ctx.actions.propose([Item(type=ItemType.TASK, title="купить хлеб, молоко и др.",
                                                    topic="fam", start_at=datetime(2026, 11, 1, tzinfo=MSK))])
    item = await env.ctx.items.get(chores.id)
    assert "rrule" not in item.meta and item.type == ItemType.TASK
    assert fam.BIRTHDAY_RE.search("ДР Коли") and fam.BIRTHDAY_RE.search("у Коли др")


async def test_market_links_go_to_wishlist(via_bot):
    env = via_bot
    link = "https://market.yandex.ru/product--naushniki/123?sku=9"
    env.llm.responses["assistant"] = news(topic="fam", lines=link)
    await send(env, link, msg_id=1)
    assert await env.ctx.items.by_source(CHAT, 1) == [] and (1, "🎉") in env.tg.reactions
    assert env.tg.sent == []  # a reaction, no reply

    env.llm.responses["assistant"] = news(topic="fam", lines="маме на новый год market.yandex.ru/cc/AbC1")
    await send(env, "маме на новый год market.yandex.ru/cc/AbC1", msg_id=2)
    assert len(await env.ctx.items.by_source(CHAT, 2)) == 1  # the text is parsed as usual
    row = await env.ctx.db.fetchone("SELECT url, note FROM wishlist WHERE url LIKE '%AbC1'")
    assert tuple(row) == ("https://market.yandex.ru/cc/AbC1", "маме на новый год")

    text = await fam.wishlist_text(env.ctx)
    assert text.split("\n") == [
        "🎁 <b>Вишлист</b>",
        '• <a href="https://market.yandex.ru/cc/AbC1">маме на новый год</a> · пт, 16 окт',
        '• <a href="https://market.yandex.ru/product--naushniki/123?sku=9">ссылка</a> · пт, 16 окт',
    ]

    # the same bare link again: no second entry, no second reaction
    env.llm.responses["assistant"] = news(topic="fam", lines=link)
    await send(env, link, msg_id=3)
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM wishlist") == 2 and (3, "🎉") not in env.tg.reactions

    # he edits the message with the note: the entry is updated in place, no second entry, no second reaction,
    # no new message (the receipt is edited)
    sent = len(env.tg.sent)
    env.llm.responses["assistant"] = news(topic="fam", lines="маме на нг market.yandex.ru/cc/AbC1")
    await edit(env, "маме на нг market.yandex.ru/cc/AbC1", msg_id=2)
    assert len(env.tg.sent) == sent and env.tg.reactions.count((2, "🎉")) == 1
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM wishlist") == 2
    assert await env.ctx.db.fetchval("SELECT note FROM wishlist WHERE url LIKE '%AbC1'") == "маме на нг"


# --- wiring ---------------------------------------------------------------------------


async def test_feature_wiring(env):
    from aiogram import Dispatcher

    from planner.features.links import feature

    assert isinstance(feature, LinksFeature)
    dp = Dispatcher()
    dp.include_router(feature.router())
    dp.include_router(feature.router())  # a fresh router per call
    assert feature.jobs() == []
    assert any(line.startswith("/gym_plan") for line in feature.help())
    assert "links_interview" in env.ctx.pending_handlers
    assert await button(env.ctx, "l:zzz", chat_id=CHAT, thread_id=None, msg_id=1) == "Кнопка устарела"
