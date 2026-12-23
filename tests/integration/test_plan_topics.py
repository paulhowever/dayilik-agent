"""The owner's plan topics. His pin in summary is read silently (👌, no cards, no words); the
bot's own plan message there is edited in place; anything else aimed at summary or itmo goes to the feed
(HARD_QUIET).

The board and the intake are being reworked (one plan in summary/itmo); the plan's wording lives in PLAN and
the board is reached through BoardFeature's public refresh_job/flush only."""

import pytest
from aiogram.types import Document, ForumTopicEdited, MessageEntity

from planner.features.board import BoardFeature, service
from planner.features.proactive import ProactiveFeature
from planner.models import Item, ItemStatus, ItemType
from tests.integration.harness import BOT_THREAD, CHAT, FEED_THREAD, ITMO, PLAN_THREADS, SUMMARY, has_card

PLAN = "пятница\nзанести справку\nкупить воду"


async def plan_live(make_live, **kw):
    board = BoardFeature(delay=None)  # the debounce off: a scenario flushes it itself
    live = await make_live(features=[board, ProactiveFeature()], **kw)
    live.board = board
    live.gpt.llm.rules = {"справку": {"type": "task", "date": "2026-10-16"}, "воду": {"type": "task",
                                                                                   "date": "2026-10-16"}}
    return live


async def titles(live) -> set[str]:
    return {i.title for i in await live.ctx.items.open_items()}


@pytest.mark.nonprod(plan_source="pin")
async def test_the_pinned_plan_is_read_silently_and_the_bot_edits_its_own_post_in_place(make_live):
    live = await plan_live(make_live)
    plan = await live.say(PLAN, thread=SUMMARY)
    await live.pin(plan)
    assert await titles(live) == {"занести справку", "купить воду"}
    assert {i.start_at.date() for i in await live.ctx.items.open_items()} == {live.clock.today()}  # «пятница»
    assert live.api.reactions() == [(plan.message_id, "👌")]
    assert live.api.sends() == [] and not has_card(live.api) and live.api.pins() == []

    # the bot's plan message: one post in summary (the one send QuietTopics lets in), then edits only
    await live.board.refresh_job(live.ctx)
    posts = live.api.in_threads((SUMMARY,))
    assert len(posts) == 1 and "купить воду" in posts[0].text
    post_id = live.api.msg_id(posts[0])
    assert (await live.ctx.kv.get(service.STATE))["summary"]["id"] == post_id

    mark = live.api.mark()
    struck = [MessageEntity(type="strikethrough", offset=PLAN.index("купить"), length=len("купить воду"))]
    await live.edit(plan, PLAN, entities=struck)  # he strikes a line out: the item closes
    assert await titles(live) == {"занести справку"}
    await live.board.flush(live.ctx)
    await live.board.refresh_job(live.ctx)
    assert live.api.in_threads(PLAN_THREADS, since=mark) == []  # no second plan post
    edits = [e for e in live.api.edits(since=mark) if e.message_id == post_id]
    assert edits and "купить воду" not in edits[-1].text and "занести справку" in edits[-1].text
    assert not has_card(live.api) and live.api.pins() == []


@pytest.mark.nonprod(plan_source="pin")
async def test_the_bot_pinned_post_is_never_read_back_as_plan(make_live):
    live = await plan_live(make_live)
    await live.say("купить воду", thread=SUMMARY)
    await live.board.refresh_job(live.ctx)
    (post,) = live.api.in_threads((SUMMARY,))
    own = live.message(post.text, thread=SUMMARY, msg_id=live.api.msg_id(post), from_bot=True)
    mark = live.api.mark()
    await live.pin(own)  # he pins the bot's plan message himself
    assert live.api.calls[mark:] == []
    assert await titles(live) == {"купить воду"}


async def test_everything_but_the_plan_post_goes_from_summary_and_itmo_to_the_feed(make_live):
    live = await (await plan_live(make_live)).with_feed()
    await live.say("купить воду", thread=SUMMARY)
    mark = live.api.mark()

    # a brief, a notifier line, a direct send and a reply in a plan topic: all of it lands in the feed
    await live.ctx.notifier.send("morning", "утро", topic="summary")
    await live.ctx.notifier.send("deadlines", "дедлайн", topic="itmo")
    await live.ctx.tg.send("прямо в summary", thread_id=SUMMARY)
    await live.ctx.tg.send("ответ в itmo", thread_id=ITMO, reply_to=1)
    sent = live.api.sends(since=mark)
    assert len(sent) == 4
    assert {m.message_thread_id for m in sent} == {FEED_THREAD}
    assert all(m.reply_parameters is None for m in sent)  # a reply cannot cross topics

    # his command typed in itmo is answered in «бот», not the feed, and deleted; summary he only reads
    mark = live.api.mark()
    typed = await live.say("/settings", thread=ITMO)
    (answer,) = live.api.sends(since=mark)
    assert answer.message_thread_id == BOT_THREAD and answer.reply_parameters is None
    assert [d.message_id for d in live.api.deletes(since=mark)] == [typed.message_id]

    # the plan post is the one exception, and only into its own topic
    mark = live.api.mark()
    await live.board.refresh_job(live.ctx)
    assert {(m.message_thread_id) for m in live.api.sends(since=mark)} <= {SUMMARY, ITMO}
    assert live.api.pins() == []


@pytest.mark.nonprod(feed=False)
async def test_without_a_feed_the_quiet_topics_fall_back_to_bot(make_live):
    live = await plan_live(make_live)
    await live.ctx.notifier.send("morning", "утро", topic="summary")
    (sent,) = live.api.sends()
    assert sent.message_thread_id == BOT_THREAD and sent.chat_id == CHAT
    assert (await live.ctx.items.query(statuses=[ItemStatus.ACTIVE])) == []


async def test_commands_typed_in_docs_get_no_answer_at_all(make_live):
    live = await make_live()
    mark = live.api.mark()
    for command in ("/settings", "/dd", "/status", "/q что завтра", "купить воду"):
        await live.say(command, thread=30)  # docs: the bot has no access there at all
    assert live.api.calls[mark:] == [] and live.gpt.asked() == []


GYM, WORK, FAM, DOCS, IT = 50, 60, 70, 30, 65  # live_env's topics; «it» is bound by the scenario


async def test_commands_buttons_and_captions_in_unread_topics_reach_no_handler(make_live):
    """it, work, me, gym, fam: not read at all, a command, a press under a card and a file's caption included."""
    live = await make_live()
    await live.ctx.topics.upsert(IT, "it")
    item = await live.ctx.items.insert(Item(type=ItemType.TASK, title="присед", topic="gym",
                                            status=ItemStatus.ACTIVE))
    mark = live.api.mark()
    for thread in (GYM, IT, WORK, FAM):
        for command in ("/glossary", "/q что завтра", "/memory", "/settings", "/dd"):
            await live.say(command, thread=thread)
    await live.say("/glossary термин", thread=IT, reply_to=777)
    await live.press(f"c:done:{item.id}:-", under=4321, thread=GYM)
    upload = live.message("", thread=GYM).model_copy(update={"text": None, "caption": "/import", "document": Document(
        file_id="d", file_unique_id="d", file_name="plan.txt", mime_type="text/plain", file_size=10)})
    await live.feed("message", upload)
    assert live.api.calls[mark:] == [] and live.gpt.asked() == []
    assert [i.title for i in await live.ctx.items.open_items()] == ["присед"]
    assert await live.usage() == []


async def test_a_rename_of_an_ignored_or_unread_topic_is_still_learned(make_live):
    live = await make_live()
    for thread, name in ((GYM, "лента"), (DOCS, "Документы 2")):
        service = live.message("", thread=thread).model_copy(
            update={"text": None, "forum_topic_edited": ForumTopicEdited(name=name)})
        await live.feed("message", service)
    assert await live.ctx.topics.role_for(GYM) == "feed"
    row = await live.ctx.db.fetchone("SELECT name, role FROM topics WHERE thread_id = ?", (DOCS,))
    assert (row[0], row[1]) == ("Документы 2", "docs")
