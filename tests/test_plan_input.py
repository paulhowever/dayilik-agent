"""The owner's message in itmo when the plan is the bot's (plan_source board): input, as in «бот»
(summary he only reads: tests/integration/test_summary_readonly.py).
The quote and every answer go to «бот»; the message goes once a receipt of what was recorded is out; an old plan
message (a line snapshot) is still edited line by line."""

from datetime import datetime, timedelta, timezone

import pytest
from aiogram.types import Message, Update, User

from planner.llm.base import LLMError
from planner.models import ItemStatus
from planner.services import plan_input
from planner.settings import DEFAULT_SETTINGS, validate_setting
from tests import test_capture
from tests.test_capture import BOT, CHAT, FORUM, OWNER, news, says, send

env = test_capture.env
SUMMARY, ITMO = 10, 20


@pytest.fixture(autouse=True)
async def board(env):
    await env.ctx.kv.set("plan_source", "board")


async def edit(env, text, *, msg_id, thread=ITMO):
    env.n += 1
    msg = Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=timezone.utc), chat=FORUM,
                  from_user=User(id=OWNER, is_bot=False, first_name="P"), text=text, message_thread_id=thread,
                  is_topic_message=True, edit_date=int(datetime(2026, 10, 16, 9, 5, tzinfo=timezone.utc).timestamp()))
    await env.dp.feed_update(env.bot, Update(update_id=env.n, edited_message=msg))


def in_plan_topics(env):
    return [s for s in env.tg.sent if s.thread_id in (SUMMARY, ITMO)]


def test_the_setting():
    assert DEFAULT_SETTINGS["plan_source"] == "board"  # a guest has no pinned plan at all
    assert validate_setting("plan_source", "PIN") == "pin" and validate_setting("plan_source", "board") == "board"
    with pytest.raises(ValueError):
        validate_setting("plan_source", "закреп")


async def test_news_in_itmo_is_quoted_in_bot_recorded_and_the_message_goes(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="зачёт по физре сегодня")
    await send(env, "зачёт по физре, поставь на сегодня", msg_id=301, thread=ITMO)
    quote, receipt = env.tg.sent
    assert (quote.thread_id, quote.reply_to) == (BOT, None)
    assert quote.text == "✍️ <i>из itmo</i>\n<blockquote>зачёт по физре, поставь на сегодня</blockquote>"
    assert (receipt.thread_id, receipt.reply_to) == (BOT, quote.msg_id) and receipt.text.startswith("📌 ! зачёт")
    (item,) = await env.ctx.items.by_source(CHAT, quote.msg_id)  # the quote holds it: nothing hangs on 301
    assert item.status == ItemStatus.ACTIVE and item.topic == "summary"
    assert await env.ctx.items.by_source(CHAT, 301) == []
    assert env.tg.deleted == [301] and in_plan_topics(env) == []


async def test_the_receipt_s_ne_to_still_takes_it_back(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить воду")
    await send(env, "купить воду", msg_id=302, thread=ITMO)
    receipt = env.tg.sent[-1]
    await test_capture.press(env, receipt)
    (item,) = await env.ctx.items.by_source(CHAT, env.tg.sent[0].msg_id)
    assert item.status == ItemStatus.DROPPED


async def test_in_itmo_the_model_is_told_where_it_was_written(env):
    env.llm.responses["assistant"] = news(topic="itmo")
    await send(env, "выложили дз по вычгему до 24.11", msg_id=303, thread=ITMO)
    content = next(c for task, _, c in env.llm.calls if task == "assistant")
    assert "в топике itmo" in content
    assert env.tg.sent[0].text.startswith("✍️ <i>из itmo</i>") and env.tg.deleted == [303]


async def test_a_question_or_a_proposal_leaves_the_message_with_a_thinking_face(env):
    env.llm.responses["assistant"] = says("успеешь")
    await send(env, "успею дз до четверга?", msg_id=304, thread=ITMO)
    quote, answer = env.tg.sent
    assert (answer.thread_id, answer.reply_to, answer.text) == (BOT, quote.msg_id, "успеешь")
    assert env.tg.deleted == [] and env.tg.reactions == [(304, "🤔")]


async def test_a_failed_model_keeps_the_message(env):
    def down(content):
        raise LLMError("down")

    env.llm.responses["assistant"] = env.llm.responses["parse"] = down  # the model is out: the parse too
    await send(env, "купить воду", msg_id=305, thread=ITMO)
    assert env.tg.deleted == [] and (305, "🤔") in env.tg.reactions  # kept as is is no reading: it stays
    assert env.tg.sent[0].text.endswith("<blockquote>купить воду</blockquote>")  # the text is safe in «бот»


async def test_pin_mode_reads_summary_line_by_line_as_before(env):
    await env.ctx.kv.set("plan_source", "pin")
    await send(env, "дз вычгем", msg_id=306, thread=ITMO)
    assert len(await env.ctx.items.by_source(CHAT, 306)) == 1
    assert env.tg.deleted == [] and test_capture.asked(env) == []


async def test_an_old_plan_message_is_still_edited_line_by_line(env):
    await env.ctx.kv.set("plan_source", "pin")
    await send(env, "дз вычгем\nкупить воду", msg_id=307, thread=ITMO)
    await env.ctx.kv.set("plan_source", "board")
    await edit(env, "дз вычгем", msg_id=307)  # «купить воду» deleted: done, as in any old pinned plan
    items = {i.title: i.status for i in await env.ctx.items.by_source(CHAT, 307)}
    assert items == {"дз вычгем": ItemStatus.ACTIVE, "купить воду": ItemStatus.DONE}
    assert test_capture.asked(env) == [] and env.tg.deleted == []


async def test_an_edit_of_a_message_not_deleted_edits_its_receipt(env):
    env.tg.fail_next("delete", RuntimeError("not an admin"))
    env.llm.responses["assistant"] = news(topic="summary", lines="купить воду")
    await send(env, "купить воду", msg_id=308, thread=ITMO)  # the receipt is out: a failed delete is only logged
    quote, receipt = env.tg.sent
    env.llm.responses["assistant"] = news(topic="summary", lines="купить молоко")
    await edit(env, "купить молоко", msg_id=308)
    (item,) = [i for i in await env.ctx.items.by_source(CHAT, quote.msg_id) if i.is_open]
    assert item.title == "купить молоко" and receipt.text.startswith("📌 купить молоко")
    assert quote.text.endswith("<blockquote>купить молоко</blockquote>")  # the quote follows the edit
    assert await env.ctx.items.by_source(CHAT, 308) == []


async def test_a_glossary_in_itmo_is_still_the_glossary(env):
    await send(env, "вычгем = вычислительная геометрия\nстата = статистика", msg_id=309, thread=ITMO)
    assert (await env.ctx.glossary.all())["вычгем"] == "вычислительная геометрия"
    assert test_capture.asked(env) == [] and env.tg.deleted == []


async def test_the_bot_s_own_answers_never_reach_the_plan_topics(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить воду", text="ок")
    await send(env, "купить воду, норм?", msg_id=310, thread=ITMO)
    assert in_plan_topics(env) == [] and all(s.thread_id == BOT for s in env.tg.sent)


async def test_the_link_to_the_quote_is_kept_for_two_weeks_whatever_the_count(env, clock):
    """An edit of a message from last week still finds its quote, however many came since; two weeks on it goes."""
    for n in range(300):
        await plan_input.link(env.ctx, CHAT, 1000 + n, 5000 + n)
    assert await plan_input.quote_of(env.ctx, CHAT, 1000) == 5000
    await plan_input.link(env.ctx, CHAT, 1, 2, keep=True)
    clock.set(clock.now() + timedelta(days=plan_input.KEEP_DAYS - 1))
    await plan_input.link(env.ctx, CHAT, 3000, 7000)
    assert await plan_input.quote_of(env.ctx, CHAT, 1000) == 5000
    assert await plan_input.source_of(env.ctx, CHAT, 2) is None  # kept: it stays
    clock.set(clock.now() + timedelta(days=2))
    await plan_input.link(env.ctx, CHAT, 3001, 7001)
    links = await env.ctx.kv.get(plan_input.STATE)
    assert len(links) == 2 and await plan_input.quote_of(env.ctx, CHAT, 1000) is None
    assert await plan_input.quote_of(env.ctx, CHAT, 3000) == 7000
    assert await env.ctx.kv.get(plan_input.KEPT) == []


async def test_a_link_of_the_old_shape_still_reads(env):
    await env.ctx.kv.set(plan_input.STATE, {f"{CHAT}:900": 4900})
    assert await plan_input.quote_of(env.ctx, CHAT, 900) == 4900
    assert await plan_input.source_of(env.ctx, CHAT, 4900) == 900


async def test_a_maybe_recorded_by_its_button_takes_the_message_away(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить воду", mode="maybe")
    await send(env, "купить воду", msg_id=312, thread=ITMO)
    assert env.tg.deleted == [] and env.tg.reactions == [(312, "🤔")]
    await test_capture.press(env, env.tg.sent[-1])
    assert await env.ctx.items.by_source(CHAT, env.tg.sent[0].msg_id)
    assert env.tg.deleted == [312]


async def test_a_maybe_on_an_edit_of_an_unseen_message_keeps_it(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить воду", mode="maybe")
    await edit(env, "купить воду", msg_id=313)
    await test_capture.press(env, env.tg.sent[-1])
    assert await env.ctx.items.by_source(CHAT, env.tg.sent[0].msg_id) and env.tg.deleted == []


async def test_links_written_at_once_are_all_kept(env):
    import asyncio

    await asyncio.gather(*(plan_input.link(env.ctx, CHAT, 2000 + n, 6000 + n) for n in range(10)))
    for n in range(10):
        assert await plan_input.quote_of(env.ctx, CHAT, 2000 + n) == 6000 + n


async def test_news_already_in_the_plan_takes_the_message_away_too(env):
    """A receipt of only «☑️ уже в плане»: what he wrote is in the plan, his message goes, no 🤔."""
    env.llm.responses["assistant"] = news(topic="summary", lines="купить воду")
    await send(env, "купить воду", msg_id=320, thread=ITMO)
    await send(env, "купить воду", msg_id=321, thread=ITMO)
    assert "уже в плане" in env.tg.sent[-1].text
    assert env.tg.deleted == [320, 321] and not [r for r in env.tg.reactions if r[1] == "🤔"]
