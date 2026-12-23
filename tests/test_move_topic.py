"""A deed recorded in the wrong topic or with a date it has not: a reply to its receipt («в itmo»,
«без дедлайна») or a chat request («перенеси … в itmo», with «Да») moves it; the assistant never says it moved
anything it did not; news that matches an item of another topic offers to move it instead of «уже в плане»."""

import pytest

from planner.features.board import service as board
from planner.models import ItemStatus, ItemType
from planner.services import assistant, chat_actions
from tests import test_capture
from tests.test_asks_phase3 import _item, yes_no
from tests.test_capture import CHAT, asked, news, says, send

env = test_capture.env

THEORY = {"теори": {"type": "task", "title": "прочитать теорию Museum", "date": "2026-10-16"}}


async def _work_receipt(env, msg_id=401):
    env.llm.rules = dict(THEORY)
    env.llm.responses["assistant"] = news(topic="summary", lines="прочитать теорию для дз Museum сегодня")
    await send(env, "закинь таску: прочитать теорию для дз музея", msg_id=msg_id)
    (item,) = await env.ctx.items.by_source(CHAT, msg_id)
    await env.ctx.items.update(item.copy(topic="work"))  # as the model put it
    await env.ctx.db.execute("UPDATE captures SET topic = 'work' WHERE src_msg_id = ?", (msg_id,))
    return item, env.tg.sent[-1]


# --- a reply to the receipt ----------------------------------------------------------------------------------

@pytest.mark.parametrize("words", ["перемести это в itmo, это по учёбе", "в итмо", "это учёба", "itmo"])
async def test_a_topic_reply_to_the_receipt_moves_the_item_without_the_model(env, words):
    item, receipt = await _work_receipt(env)
    await send(env, words, msg_id=402, reply_to=receipt.msg_id)
    moved = await env.ctx.items.get(item.id)
    assert moved.topic == "itmo" and moved.start_at == item.start_at
    assert receipt.text.endswith("· itmo") and receipt.buttons() == ["cap:1:undo"]
    assert asked(env) == ["assistant"]
    assert (await env.ctx.messages.get(CHAT, 401))["topic"] == "itmo"
    assert moved in await board.study_items(env.ctx)


@pytest.mark.parametrize("words", ["без даты", "без дедлайна", "в itmo, без дедлайна"])
async def test_without_a_date_reply_drops_the_date(env, words):
    item, receipt = await _work_receipt(env)
    await send(env, words, msg_id=403, reply_to=receipt.msg_id)
    moved = await env.ctx.items.get(item.id)
    assert moved.start_at is None and moved.end_at is None and moved.type == ItemType.TASK
    assert moved.topic == ("itmo" if "itmo" in words else "work")
    assert "16.10" not in receipt.text and asked(env) == ["assistant"]


async def test_the_move_is_undone_by_ne_to_with_the_rest(env):
    item, receipt = await _work_receipt(env)
    await send(env, "в itmo", msg_id=404, reply_to=receipt.msg_id)
    await send(env, "отмена", msg_id=405, reply_to=receipt.msg_id)
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.DROPPED


@pytest.mark.parametrize("words", ["в семь", "в 19:00"])
async def test_a_time_reply_is_a_time_not_a_topic(env, words):
    item, receipt = await _work_receipt(env)
    await send(env, words, msg_id=407, reply_to=receipt.msg_id)
    moved = await env.ctx.items.get(item.id)
    assert moved.topic == "work" and moved.start_at is not None


async def test_other_replies_still_go_to_the_model(env):
    _, receipt = await _work_receipt(env)
    env.llm.responses["assistant"] = says("часа два")
    await send(env, "это надолго?", msg_id=406, reply_to=receipt.msg_id)
    assert asked(env) == ["assistant", "assistant"]


# --- a request in the chat -----------------------------------------------------------------------------------

def move(arg, text="Предлагаю перенести"):
    return says(text, action="move", action_arg=arg)


async def test_a_move_request_proposes_and_moves_only_on_yes(env):
    item = await _item(env, "прочитать теорию для дз Museum + физика", day=16, topic="work")
    env.llm.responses["assistant"] = move("itmo без даты: теория museum", text="Переместил в itmo")
    await send(env, "перемести теорию по музею в itmo, без дедлайна", msg_id=410)
    sent = env.tg.sent[-1]
    assert sent.text.startswith("<b>Перенести?</b> прочитать теорию") and "itmo" in sent.text
    assert "Переместил" not in sent.text
    assert (await env.ctx.items.get(item.id)).topic == "work"
    assert "itmo" in await chat_actions.resolve(env.ctx, yes_no(sent), True)
    moved = await env.ctx.items.get(item.id)
    assert moved.topic == "itmo" and moved.start_at is None


async def test_a_move_to_a_topic_outside_the_plan_is_not_proposed(env):
    assert chat_actions.normalize("move", "docs: теория") is None
    assert chat_actions.normalize("move", "bot: теория") is None
    assert chat_actions.normalize("move", "itmo: ") is None


async def test_a_move_without_a_matching_item_says_so(env):
    env.llm.responses["assistant"] = move("itmo: отчёт по физике")
    await send(env, "перенеси отчёт по физике в итмо", msg_id=411)
    sent = env.tg.sent[-1]
    assert "Не нашёл в плане" in sent.text and sent.kb is None


def test_the_prompt_names_the_move_action_and_no_made_up_rules():
    part = chat_actions.prompt_part()
    assert "move" in part and "itmo" in part
    for role in (assistant.ROLE, assistant.ROLE_CAPTURE):
        assert "только бот" not in role and "move" in role


# --- the assistant never claims what it did not do -------------------------------------------------------------

@pytest.mark.parametrize("claim", ["Переместил в itmo", "Готово, перенёс задачу в itmo", "Удалил из плана",
                                   "записал"])
async def test_a_claimed_deed_without_an_action_is_not_said(env, claim):
    item = await _item(env, "прочитать теорию", topic="work")
    env.llm.responses["assistant"] = says(claim)
    await send(env, "перемести это в itmo", msg_id=420)
    sent = env.tg.sent[-1]
    assert claim not in sent.text and "не " in sent.text.lower()
    assert (await env.ctx.items.get(item.id)).topic == "work"


@pytest.mark.parametrize("answer", ["Я не удалил его: напиши, какой пункт", "Я бы перенёс её на пятницу"])
async def test_an_honest_answer_is_left_as_it_is(env, answer):
    env.llm.responses["assistant"] = says(answer)
    await send(env, "удали это", msg_id=421)
    assert env.tg.sent[-1].text == answer


# --- «уже в плане» in another topic --------------------------------------------------------------------------

async def test_news_matching_an_item_of_another_topic_offers_to_move_it(env):
    item, _ = await _work_receipt(env)
    env.llm.responses["assistant"] = news(topic="itmo", lines="прочитать теорию для дз Museum сегодня")
    await send(env, "продублируй в itmo", msg_id=430)
    sent = env.tg.sent[-1]
    assert "уже есть в work" in sent.text and "перенести в itmo?" in sent.text
    assert "уже в плане" not in sent.text
    (data,) = [b for b in sent.buttons() if b.startswith("ia:")]
    await chat_actions.resolve(env.ctx, int(data.split(":")[1]), True)
    assert (await env.ctx.items.get(item.id)).topic == "itmo"
    assert await env.ctx.items.by_source(CHAT, 430) == []  # no second item
