"""The bot's side, through the production dispatcher: the
owner's study commands, an unknown command, a command of his in a plan topic."""

from __future__ import annotations

from datetime import timedelta

import pytest

from planner.features.study import StudyFeature
from planner.models import Item, ItemStatus, ItemType
from tests.fakes import live_env
from tests.integration.harness import BOT_THREAD, FEED_THREAD, ITMO, OWNER, SUMMARY, Live, plain, private

WORK_THREAD = 60  # «work» in live_env: a topic the bot does not read


@pytest.fixture
async def make_live(db, clock, tmp_path):
    made: list[Live] = []

    async def make(*, features=None, **settings) -> Live:
        settings.setdefault("data_dir", str(tmp_path))
        live = Live(await live_env(db, clock, features=features or [], **settings))
        made.append(live)
        return live

    yield make
    for live in made:
        if live.ctx.tenants is not None:
            await live.ctx.tenants.close()
        if live.ctx.access is not None:
            await live.ctx.access.repo.db.close()
        await live.bot.session.close()


async def study_live(make_live) -> Live:
    live = await make_live(features=[StudyFeature()])
    when = live.clock.now() + timedelta(days=1)
    await live.ctx.items.insert(Item(ItemType.DEADLINE, "лаба 2", status=ItemStatus.ACTIVE, topic="itmo",
                                     subject="стата", start_at=when))
    await live.ctx.items.insert(Item(ItemType.TASK, "купить воду", status=ItemStatus.ACTIVE, topic="summary",
                                     start_at=when))
    return live


WHERE = [pytest.param({"thread": BOT_THREAD}, id="bot"), pytest.param({"chat": private(OWNER)}, id="dm")]


@pytest.mark.parametrize("where", WHERE)
@pytest.mark.parametrize("command", ["/day", "/dd", "/pairs"])
async def test_the_owner_gets_an_answer_to_his_study_commands(make_live, where, command):
    live = await study_live(make_live)
    await live.say(command, **where)
    texts = [plain(t) for t in live.api.texts()]
    assert len(texts) == 1 and texts[0] and "Нет такой команды" not in texts[0]


async def test_his_day_and_dd_list_his_plan(make_live):
    live = await study_live(make_live)
    await live.say("/day")
    assert "купить воду" in plain(live.api.texts()[-1])
    await live.say("/dd")
    assert plain(live.api.texts()[-1]).count("лаба 2") == 1  # his itmo deadline once, not in two lists


async def test_his_dd_has_no_notes_from_me(make_live):
    live = await study_live(make_live)
    for topic, title in (("me", "хочу гитару"), ("it", "почитать про asyncio")):
        await live.ctx.items.insert(Item(ItemType.NOTE, title, status=ItemStatus.ACTIVE, topic=topic))
    await live.say("/dd")
    text = plain(live.api.texts()[-1])
    assert "почитать про asyncio" in text and "хочу гитару" not in text


async def test_his_unknown_command_gets_one_line(make_live):
    live = await study_live(make_live)
    await live.say("/foo")
    await live.say("/foo", chat=private(OWNER))
    assert [plain(t) for t in live.api.texts()] == ["Нет такой команды. Что умею — /help."] * 2


async def test_a_command_in_a_topic_the_bot_does_not_read_stays_silent(make_live):
    live = await study_live(make_live)
    await live.say("/day", thread=WORK_THREAD)
    await live.say("/foo", thread=WORK_THREAD)
    assert live.api.sends() == []


async def plan_topic_live(make_live) -> Live:
    """The owner's setup: the board, the feed bound."""
    live = await (await study_live(make_live)).with_feed()
    await live.ctx.kv.set("plan_source", "board")
    return live


@pytest.mark.parametrize("thread", [ITMO])
@pytest.mark.parametrize("command", ["/status", "/dd"])
async def test_his_command_in_a_plan_topic_is_answered_in_bot_and_deleted(make_live, thread, command):
    live = await plan_topic_live(make_live)
    msg = await live.say(command, thread=thread)
    sends = live.api.sends()
    assert len(sends) == 1 and sends[0].message_thread_id == BOT_THREAD  # not the feed, not the plan topic
    assert [d.message_id for d in live.api.deletes()] == [msg.message_id]


async def test_his_unknown_command_in_a_plan_topic_stays_with_a_thinking_face(make_live):
    live = await plan_topic_live(make_live)
    msg = await live.say("/foo", thread=ITMO)  # summary he only reads
    (sent,) = live.api.sends()
    assert sent.message_thread_id == BOT_THREAD and plain(sent.text) == "Нет такой команды. Что умею — /help."
    assert live.api.deletes() == [] and live.api.reactions() == [(msg.message_id, "🤔")]


async def test_the_bots_own_sends_to_a_plan_topic_still_go_to_the_feed(make_live):
    live = await plan_topic_live(make_live)
    await live.ctx.tg.send("прямо в summary", thread_id=SUMMARY)
    (sent,) = live.api.sends()
    assert sent.message_thread_id == FEED_THREAD
