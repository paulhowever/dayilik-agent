"""A move in the chat carries a date: «перенесли» without one asks «на какое число?», a date said in the request or in
the next message proposes the move with «Да», and «Уже так» is said only when the item really is so. The model's
answers below include the hard ones: capture lines instead of a move, a move that names only the topic."""

from datetime import date

import pytest

from planner.models import ItemType
from planner.services import chat_actions
from tests import test_capture
from tests.test_asks_phase3 import _item, yes_no
from tests.test_capture import CHAT, news, says, send

env = test_capture.env


async def _klk(env):
    """The colloquium on Tue 20.10, in itmo."""
    return await _item(env, "клк по вч гему", day=20, type=ItemType.EVENT, topic="itmo", stage="do")


def _day(env, item):
    return env.ctx.clock.local(item.start_at).date() if item.start_at else None


async def test_moved_news_without_a_date_asks_when_and_records_nothing(env):
    klk = await _klk(env)
    env.llm.responses["assistant"] = news(topic="itmo", lines="клк по вычгем — дата уточняется")
    await send(env, "клк по вычгему перенесли", msg_id=501)
    sent = env.tg.sent[-1]
    assert await env.ctx.items.by_source(CHAT, 501) == []  # no undated twin
    assert "на какое число" in sent.text.lower() and "клк по вч гему" in sent.text and sent.kb is None
    assert _day(env, await env.ctx.items.get(klk.id)) == date(2026, 10, 20)


async def test_the_next_message_with_a_date_proposes_the_move(env):
    klk = await _klk(env)
    env.llm.responses["assistant"] = news(topic="itmo", lines="клк по вычгем — дата уточняется")
    await send(env, "клк по вычгему перенесли", msg_id=502)
    calls = len(env.llm.calls)
    await send(env, "на 27е", msg_id=503)
    sent = env.tg.sent[-1]
    assert len(env.llm.calls) == calls  # the date answers the bot's question: no model
    assert sent.text.startswith("<b>Перенести?</b> клк по вч гему") and "27" in sent.text
    assert "перенёс" in await chat_actions.resolve(env.ctx, yes_no(sent), True)
    assert _day(env, await env.ctx.items.get(klk.id)) == date(2026, 10, 27)


@pytest.mark.parametrize("arg", ["itmo: клк", "itmo: клк вч"])
async def test_a_date_in_the_request_moves_the_dated_item_not_already_so(env, arg):
    """The model names only the topic: the move has no date and the item is in itmo, yet not «Уже так». Of equally
    good matches the dated item moves, not its undated twin."""
    klk = await _klk(env)
    await _item(env, "клк по вычгем", topic="itmo", stage="do")  # the undated twin
    env.llm.responses["assistant"] = says("Предлагаю перенести.", action="move", action_arg=arg)
    await send(env, "в itmo перенеси клк на 27е число", msg_id=504)
    sent = env.tg.sent[-1]
    assert not sent.text.startswith("Уже так")
    assert sent.text.startswith("<b>Перенести?</b> клк по вч гему · вт 20.10") and "27" in sent.text
    await chat_actions.resolve(env.ctx, yes_no(sent), True)
    moved = await env.ctx.items.get(klk.id)
    assert _day(env, moved) == date(2026, 10, 27) and moved.topic == "itmo" and moved.all_day


async def test_the_models_date_moves_it(env):
    klk = await _klk(env)
    env.llm.responses["assistant"] = says("Предлагаю перенести.", action="move", action_arg="на 27.10: клк")
    await send(env, "клк перенесли на 27.10", msg_id=505)
    await chat_actions.resolve(env.ctx, yes_no(env.tg.sent[-1]), True)
    assert _day(env, await env.ctx.items.get(klk.id)) == date(2026, 10, 27)


async def test_already_so_only_when_the_date_is_the_same(env):
    await _klk(env)
    env.llm.responses["assistant"] = says("Предлагаю перенести.", action="move", action_arg="на 20.10: клк")
    await send(env, "клк на 20.10", msg_id=506)
    assert env.tg.sent[-1].text.startswith("Уже так: клк по вч гему · вт 20.10")


async def test_a_date_complaint_without_a_date_to_move_to_asks_instead_of_already_so(env):
    """«клк всё ещё стоит на 20 число»: the model names only itmo again — never «Уже так»."""
    await _klk(env)
    env.llm.responses["assistant"] = says("Предлагаю перенести.", action="move", action_arg="itmo: клк")
    await send(env, "клк всё ещё стоит на 20 число", msg_id=507)
    sent = env.tg.sent[-1]
    assert not sent.text.startswith("Уже так") and "на какое число" in sent.text.lower()


async def test_only_the_next_message_answers_when(env):
    klk = await _klk(env)
    env.llm.responses["assistant"] = news(topic="itmo", lines="клк по вычгем — дата уточняется")
    await send(env, "клк по вычгему перенесли", msg_id=509)
    env.llm.responses["assistant"] = says("ок")
    await send(env, "а что завтра?", msg_id=510)
    await send(env, "на 27е", msg_id=511)
    assert env.tg.sent[-1].text == "ок"
    assert _day(env, await env.ctx.items.get(klk.id)) == date(2026, 10, 20)


async def test_moved_news_of_nothing_in_the_plan_is_still_news(env):
    env.llm.responses["assistant"] = news(topic="itmo", lines="пара по физике перенесена")
    await send(env, "пару по физике перенесли", msg_id=508)
    assert len(await env.ctx.items.by_source(CHAT, 508)) == 1


@pytest.mark.parametrize(("text", "day"), [
    ("на 12.11", date(2026, 11, 12)), ("на 5 декабря", date(2026, 12, 5)), ("на 1 марта", date(2027, 3, 1)),
    ("на 27е число", date(2026, 10, 27)), ("на 17-го", date(2026, 10, 17)), ("на 27", date(2026, 10, 27)),
    ("на пт", date(2026, 10, 23)), ("на завтра", date(2026, 10, 17)), ("на 31е", date(2026, 10, 31)),
    ("на 15:30", None), ("на 2 часа", None), ("1.5 часа", None), ("2 недели", None), ("висит 10 дней", None),
])
def test_the_day_he_names(text, day):
    from planner.services.chat_actions.move import parse_day
    assert parse_day(text, date(2026, 10, 16)) == day


def test_a_31st_skips_a_month_without_one():
    from planner.services.chat_actions.move import parse_day
    assert parse_day("31е", date(2026, 11, 3)) == date(2026, 12, 31)


async def test_the_verb_first_and_a_month_name(env):
    klk = await _klk(env)
    env.llm.responses["assistant"] = news(topic="itmo", lines="клк по вычгем 28 октября")
    await send(env, "перенесли клк на 28 октября", msg_id=520)
    sent = env.tg.sent[-1]
    assert await env.ctx.items.by_source(CHAT, 520) == []
    assert sent.text.startswith("<b>Перенести?</b> клк по вч гему") and "28 окт" in sent.text
    await chat_actions.resolve(env.ctx, yes_no(sent), True)
    assert _day(env, await env.ctx.items.get(klk.id)) == date(2026, 10, 28)


async def test_more_news_than_the_move_is_still_recorded(env):
    await _klk(env)
    env.llm.responses["assistant"] = news(topic="itmo", lines="клк по вычгем на 27.10\nдз по стате до 20.10")
    await send(env, "клк перенесли на 27.10, и ещё дз по стате до 20.10", msg_id=521)
    assert len(await env.ctx.items.by_source(CHAT, 521)) == 2


@pytest.mark.parametrize("text", ["перенёс сайт на новый сервер", "завтра перенесу клк"])
async def test_his_own_deed_or_promise_is_not_moved_news(env, text):
    await _item(env, "перенести сайт на новый сервер", topic="it")
    await _klk(env)
    env.llm.responses["assistant"] = news(topic="summary", lines=text)
    await send(env, text, msg_id=522)
    assert "на какое число" not in env.tg.sent[-1].text.lower()


async def test_a_reply_to_a_receipt_ends_the_question(env):
    klk = await _klk(env)
    env.llm.responses["assistant"] = news(topic="itmo", lines="клк по вычгем — дата уточняется")
    await send(env, "клк по вычгему перенесли", msg_id=523)
    env.llm.responses["assistant"] = news(topic="summary", lines="купить воду")
    await send(env, "купить воду", msg_id=524)
    receipt = env.tg.sent[-1]
    await send(env, "пт", msg_id=525, reply_to=receipt.msg_id)
    await send(env, "на 27е", msg_id=526)
    assert _day(env, await env.ctx.items.get(klk.id)) == date(2026, 10, 20)


async def test_a_number_in_the_title_is_no_date_talk(env):
    await _item(env, "клк по вч гему 2", topic="itmo")
    env.llm.responses["assistant"] = says("Предлагаю перенести.", action="move", action_arg="itmo: клк вч гему 2")
    await send(env, "перенеси клк по вч гему 2 в itmo", msg_id=527)
    assert env.tg.sent[-1].text.startswith("Уже так")


def test_a_move_with_a_date_normalizes():
    assert chat_actions.normalize("move", "на 27.10: клк") is not None
    assert chat_actions.normalize("move", "на ?: клк") is not None
    assert chat_actions.normalize("move", "на 27е число: клк") is not None
    assert chat_actions.normalize("move", "на 5 декабря: клк").arg.split(" ")[2] == "5_декабря"


async def test_an_old_pending_move_button_still_works(env):
    """A row written without a date: «itmo 0 <id>»."""
    item = await _item(env, "прочитать теорию", topic="work")
    await env.ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES ('move', ?, '')",
                             (f"itmo 0 {item.id}",))
    row = await env.ctx.db.fetchone("SELECT max(id) AS id FROM chat_actions")
    assert "itmo" in await chat_actions.resolve(env.ctx, row["id"], True)
    assert (await env.ctx.items.get(item.id)).topic == "itmo"


# --- «на пятницу» said on a Friday is the next Friday ---

async def test_a_move_to_today_s_weekday_goes_to_next_week_not_already_so(env):
    """The clock is Fri 16.10; the colloquium is today."""
    klk = await _item(env, "клк по вч гему", day=16, type=ItemType.EVENT, topic="itmo", stage="do")
    env.llm.responses["assistant"] = says("Предлагаю перенести.", action="move", action_arg="itmo: клк")
    await send(env, "перенеси клк на пятницу", msg_id=530)
    sent = env.tg.sent[-1]
    assert not sent.text.startswith("Уже так")
    assert sent.text.startswith("<b>Перенести?</b> клк по вч гему") and "23" in sent.text
    await chat_actions.resolve(env.ctx, yes_no(sent), True)
    assert _day(env, await env.ctx.items.get(klk.id)) == date(2026, 10, 23)


async def test_a_reply_of_today_s_weekday_to_a_receipt_dates_it_next_week(env):
    env.llm.responses["assistant"] = news(topic="summary", lines="купить хлеб")
    await send(env, "купить хлеб", msg_id=531)
    receipt = env.tg.sent[-1]
    await send(env, "на пятницу", msg_id=532, reply_to=receipt.msg_id)
    (item,) = await env.ctx.items.by_source(CHAT, 531)
    assert _day(env, item) == date(2026, 10, 23)


def test_a_weekday_shown_not_moved_stays_today():
    """«/day пт» on a Friday asks about today: only a date being set looks ahead."""
    from planner.text.dates import parse_date_input
    assert parse_date_input("пт", date(2026, 10, 16)) == date(2026, 10, 16)
