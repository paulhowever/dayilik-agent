"""«удали / убери X» proposes «Убрать из плана?» with «Да» (it removes the item, not just its date), and news that
names an item of the plan with another day («коллок» for «клк») gets «🔁 это …: перенести» under its receipt."""

from datetime import date

import pytest

from planner.models import ItemStatus, ItemType
from planner.services import capture, chat_actions
from tests import test_capture
from tests.test_asks_phase3 import _item, yes_no
from tests.test_capture import CHAT, news, says, send

env = test_capture.env


async def _klk(env, day=20):
    return await _item(env, "клк по вч гему", day=day, type=ItemType.EVENT, topic="itmo", stage="do")


def _day(env, item):
    return env.ctx.clock.local(item.start_at).date() if item.start_at else None


@pytest.mark.parametrize(("text", "arg"), [
    ("убери клк по вч гему", "без даты: клк по вч гему"),  # the model's answer
    ("нет, просто убери", "без даты: клк по вч гему"),
    ("удали клк по вч гему", "без даты: клк по вч гему"),
])
async def test_remove_is_a_removal_not_a_date_off(env, text, arg):
    klk = await _klk(env)
    env.llm.responses["assistant"] = says("Предлагаю убрать.", action="move", action_arg=arg)
    await send(env, text, msg_id=601)
    sent = env.tg.sent[-1]
    assert sent.text.startswith("<b>Убрать из плана?</b> клк по вч гему"), sent.text
    assert (await env.ctx.items.get(klk.id)).status == ItemStatus.ACTIVE  # nothing before «Да»
    assert "убрал" in await chat_actions.resolve(env.ctx, yes_no(sent), True)
    assert (await env.ctx.items.get(klk.id)).status == ItemStatus.DROPPED


async def test_remove_after_its_date_went_off_is_no_already_so(env):
    klk = await _klk(env, day=None)  # «Да» on «→ без даты»
    env.llm.responses["assistant"] = says("Предлагаю убрать.", action="move", action_arg="без даты: клк по вч гему")
    await send(env, "нет, просто убери", msg_id=602)
    assert not env.tg.sent[-1].text.startswith("Уже так")
    await chat_actions.resolve(env.ctx, yes_no(env.tg.sent[-1]), True)
    assert (await env.ctx.items.get(klk.id)).status == ItemStatus.DROPPED


async def test_the_models_drop_removes_it(env):
    klk = await _klk(env)
    env.llm.responses["assistant"] = says("Предлагаю убрать.", action="drop", action_arg="клк по вч гему")
    await send(env, "удали клк по вч гему", msg_id=603)
    await chat_actions.resolve(env.ctx, yes_no(env.tg.sent[-1]), True)
    assert (await env.ctx.items.get(klk.id)).status == ItemStatus.DROPPED


async def test_the_question_about_a_series_says_its_rule(env):
    """capture.line without the topic is the confirmations' line: the rule, no «🔁», no first day. A series is not
    found by its name (done.items_matched skips it): «это» after its receipt is the way to such a question."""
    env.llm.rules = {"стрижк": {"type": "task", "title": "стрижка"}}
    env.llm.responses["assistant"] = news(topic="me", lines="стрижка раз в 2 недели")
    await send(env, "стрижка раз в 2 недели", msg_id=611)
    (series,) = await env.ctx.items.by_source(CHAT, 611)
    assert capture.line(env.ctx, series, topic=False) == "стрижка · раз в 2 нед.: пт"
    env.llm.responses["assistant"] = says("Предлагаю убрать.", action="drop", action_arg="стрижка")
    await send(env, "убери это", msg_id=612)
    assert env.tg.sent[-1].text.startswith("<b>Убрать из плана?</b> стрижка · раз в 2 нед.: пт"), env.tg.sent[-1].text


async def test_taking_the_date_off_is_still_a_date_off(env):
    klk = await _klk(env)
    env.llm.responses["assistant"] = says("Предлагаю.", action="move", action_arg="без даты: клк по вч гему")
    await send(env, "убери дату у клк по вч гему", msg_id=604)
    await chat_actions.resolve(env.ctx, yes_no(env.tg.sent[-1]), True)
    moved = await env.ctx.items.get(klk.id)
    assert moved.status == ItemStatus.ACTIVE and moved.start_at is None


async def test_klk_is_kollok():
    assert chat_actions.base.WORD_SYNONYMS.get("клк") == "коллок"


async def test_news_of_the_same_item_on_another_day_offers_to_move_it(env):
    klk = await _klk(env)
    env.llm.rules = {"коллок": {"type": "deadline", "title": "коллок", "date": "2026-10-30"}}
    env.llm.responses["assistant"] = news(topic="itmo", lines="коллок через 2 недели")
    await send(env, "коллок через 2 недели", msg_id=605)
    sent = env.tg.sent[-1]
    (new,) = await env.ctx.items.by_source(CHAT, 605)
    buttons = [b for b in sent.kb.inline_keyboard for b in b if b.callback_data.startswith("ia:")]
    assert len(buttons) == 1 and "клк по вч гему" in buttons[0].text and "30" in buttons[0].text
    await chat_actions.resolve(env.ctx, int(buttons[0].callback_data.split(":")[1]), True)
    assert _day(env, await env.ctx.items.get(klk.id)) == date(2026, 10, 30)
    assert (await env.ctx.items.get(new.id)).status == ItemStatus.DROPPED  # one item, not two


async def test_news_of_something_else_gets_no_same_button(env):
    await _klk(env)
    env.llm.rules = {"лаба": {"type": "deadline", "title": "лаба по стате", "date": "2026-10-30"}}
    env.llm.responses["assistant"] = news(topic="itmo", lines="лаба по стате до 30.10")
    await send(env, "лаба по стате до 30.10", msg_id=606)
    sent = env.tg.sent[-1]
    assert not [b for row in (sent.kb.inline_keyboard if sent.kb else []) for b in row
                if b.callback_data.startswith("ia:")]


async def test_another_numbered_deed_gets_no_same_button(env):
    """«лаба 2 по стате» news while «лаба 1 по стате» is on 20.10 — not the same deed."""
    await _item(env, "лаба 1 по стате", day=20, type=ItemType.DEADLINE, topic="itmo")
    env.llm.rules = {"лаба": {"type": "deadline", "title": "лаба 2 по стате", "date": "2026-10-30"}}
    env.llm.responses["assistant"] = news(topic="itmo", lines="лаба 2 по стате до 30.10")
    await send(env, "лаба 2 по стате до 30.10", msg_id=607)
    sent = env.tg.sent[-1]
    assert not [b for row in (sent.kb.inline_keyboard if sent.kb else []) for b in row
                if b.callback_data.startswith("ia:")]


async def test_a_drop_names_all_its_words(env):
    await _item(env, "лаба по матану", topic="itmo")
    env.llm.responses["assistant"] = says("Предлагаю убрать.", action="drop", action_arg="дз по матану")
    await send(env, "удали дз по матану", msg_id=608)
    assert env.tg.sent[-1].text.startswith("Не нашёл в плане") and env.tg.sent[-1].kb is None


async def test_a_date_word_in_the_title_is_still_a_removal(env):
    item = await _item(env, "лаба по численным методам", day=20, topic="itmo")
    env.llm.responses["assistant"] = says("Предлагаю.", action="move", action_arg="без даты: лаба численные методы")
    await send(env, "удали лабу по численным методам", msg_id=609)
    assert env.tg.sent[-1].text.startswith("<b>Убрать из плана?</b> лаба по численным методам")
    await chat_actions.resolve(env.ctx, yes_no(env.tg.sent[-1]), True)
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.DROPPED


async def test_a_drop_the_model_named_for_a_date_off_takes_the_date_off(env):
    klk = await _klk(env)
    env.llm.responses["assistant"] = says("Предлагаю.", action="drop", action_arg="клк по вч гему")
    await send(env, "убери дату у клк по вч гему", msg_id=610)
    assert env.tg.sent[-1].text.startswith("<b>Перенести?</b>")
    await chat_actions.resolve(env.ctx, yes_no(env.tg.sent[-1]), True)
    moved = await env.ctx.items.get(klk.id)
    assert moved.status == ItemStatus.ACTIVE and moved.start_at is None


async def test_this_is_the_item_of_the_last_receipt(env):
    old = await _klk(env)
    env.llm.rules = {"коллок": {"type": "deadline", "title": "коллок", "date": "2026-10-30"}}
    env.llm.responses["assistant"] = news(topic="itmo", lines="коллок через 2 недели")
    await send(env, "коллок через 2 недели", msg_id=611)
    (new,) = await env.ctx.items.by_source(CHAT, 611)
    env.llm.responses["assistant"] = says("Предлагаю убрать.", action="drop", action_arg="коллок")
    await send(env, "убери это", msg_id=612)
    await chat_actions.resolve(env.ctx, yes_no(env.tg.sent[-1]), True)
    assert (await env.ctx.items.get(new.id)).status == ItemStatus.DROPPED
    assert (await env.ctx.items.get(old.id)).status == ItemStatus.ACTIVE


async def test_the_same_button_after_the_new_item_closed_changes_nothing(env):
    klk = await _klk(env)
    env.llm.rules = {"коллок": {"type": "deadline", "title": "коллок", "date": "2026-10-30"}}
    env.llm.responses["assistant"] = news(topic="itmo", lines="коллок через 2 недели")
    await send(env, "коллок через 2 недели", msg_id=613)
    (new,) = await env.ctx.items.by_source(CHAT, 613)
    (button,) = [b for row in env.tg.sent[-1].kb.inline_keyboard for b in row if b.callback_data.startswith("ia:")]
    await env.ctx.actions.done(new.id)
    assert "уже закрыто" in await chat_actions.resolve(env.ctx, int(button.callback_data.split(":")[1]), True)
    assert _day(env, await env.ctx.items.get(klk.id)) == date(2026, 10, 20)
