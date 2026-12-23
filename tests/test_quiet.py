"""The bot never posts into summary/itmo: sends are redirected to the bot topic at the HTTP layer."""

from aiogram.methods import CopyMessage, SendMessage, SetMessageReaction
from aiogram.types import ReplyParameters

from planner.bot.quiet import QuietTopics
from tests.fakes import CHAT, make_env, test_bot


async def _run(env, method):
    seen = []

    async def make_request(bot, m):
        seen.append(m)
        return True

    await QuietTopics(env.ctx)(make_request, test_bot(), method)
    return seen[0]


async def test_summary_and_itmo_go_to_the_bot_topic(db, clock):
    env = await make_env(db, clock)
    await env.ctx.topics.upsert(90, "бот")
    for thread in (10, 20):  # summary, itmo
        m = await _run(env, SendMessage(chat_id=CHAT, text="x", message_thread_id=thread,
                                        reply_parameters=ReplyParameters(message_id=5)))
        assert m.message_thread_id == 90 and m.reply_parameters is None


async def test_other_topics_and_non_sends_are_untouched(db, clock):
    env = await make_env(db, clock)
    await env.ctx.topics.upsert(90, "бот")
    await env.ctx.topics.upsert(95, "random")
    other = await _run(env, SendMessage(chat_id=CHAT, text="x", message_thread_id=95))
    assert other.message_thread_id == 95
    copy = await _run(env, CopyMessage(chat_id=CHAT, from_chat_id=CHAT, message_id=1, message_thread_id=10))
    assert copy.message_thread_id == 90  # a copy into summary is redirected too
    reaction = await _run(env, SetMessageReaction(chat_id=CHAT, message_id=1))
    assert reaction.message_id == 1


async def test_without_a_bot_topic_it_goes_to_general(db, clock):
    env = await make_env(db, clock)
    m = await _run(env, SendMessage(chat_id=CHAT, text="x", message_thread_id=10))
    assert m.message_thread_id is None


# --- the groupmates' chat: only the study layer posts there ---------------------------------------------------

GROUP = -1009990001


async def _guarded(env, method):
    from planner.bot.quiet import GroupOutput

    seen = []

    async def make_request(bot, m):
        seen.append(m)
        return True

    await GroupOutput(env.ctx)(make_request, test_bot(), method)
    return seen


async def test_an_unmarked_send_to_the_group_chat_does_not_go_out(db, clock):
    import pytest

    from planner.bot.quiet import GroupPostRefused

    env = await make_env(db, clock, group_chat_id=GROUP)
    for method in (SendMessage(chat_id=GROUP, text="личный план"),
                   CopyMessage(chat_id=GROUP, from_chat_id=CHAT, message_id=1)):
        with pytest.raises(GroupPostRefused):
            await _guarded(env, method)
    assert await _guarded(env, SendMessage(chat_id=CHAT, text="x")) != []  # the owner's chat is not touched
    assert await _guarded(env, SetMessageReaction(chat_id=GROUP, message_id=1)) != []  # not a send


async def test_the_study_layer_posts_to_the_group_chat(db, clock):
    from planner.topics import group_post

    env = await make_env(db, clock, group_chat_id=GROUP)
    with group_post():
        assert await _guarded(env, SendMessage(chat_id=GROUP, text="📌 лаба 3")) != []


async def test_unread_topics_are_always_quiet_whatever_the_setting(db, clock):
    """it, work, me, gym, fam are not read (UNREAD_ROLES): a send there goes to the bot topic even when the
    owner's quiet_topics leaves them out (fam was never in the default list)."""
    env = await make_env(db, clock)
    await env.ctx.topics.upsert(90, "бот")
    await env.ctx.topics.upsert(65, "it")
    await env.ctx.kv.set("quiet_topics", ["summary", "itmo"])
    for thread in (40, 50, 60, 65, 70):  # me, gym, work, it, fam
        m = await _run(env, SendMessage(chat_id=CHAT, text="x", message_thread_id=thread))
        assert m.message_thread_id == 90, thread
