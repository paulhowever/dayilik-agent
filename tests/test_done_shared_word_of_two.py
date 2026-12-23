"""One shared word of two names another deed, not this one: «дневник по практике» does not find «КР по вычгему
на практике», although half the words would be enough by score alone (done.py DONE_SCORE = 0.5)."""

from datetime import datetime

from planner.models import Item, ItemStatus, ItemType
from planner.services import chat_actions
from tests import test_capture
from tests.test_asks_phase3 import _item
from tests.test_capture import MSK, says, send

env = test_capture.env


async def _kr(env):
    return await _item(env, "КР по вычгему на практике", day=7, type=ItemType.DEADLINE, topic="itmo")


async def test_one_shared_word_of_two_names_no_item(env):
    await _kr(env)
    assert await chat_actions.items_matched(env.ctx, "дневник по практике") == []


async def test_the_deed_itself_is_still_found(env):
    """The control: the same words name the deed first when it is open."""
    await _kr(env)
    deed = await _item(env, "дневник по практике", day=10, type=ItemType.DEADLINE, topic="itmo")
    assert (await chat_actions.items_matched(env.ctx, "дневник по практике"))[0].id == deed.id


async def test_a_move_of_a_closed_deed_never_proposes_another(env):
    kr = await _kr(env)
    await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title="дневник по практике", status=ItemStatus.DONE,
                                    topic="itmo", start_at=datetime(2026, 10, 10, tzinfo=MSK), all_day=True))
    env.llm.responses["assistant"] = says("Предлагаю перенести.", action="move",
                                          action_arg="на 20.01: дневник по практике")
    await send(env, "поставь таску: дневник по практике до 20 января", msg_id=601)
    sent = env.tg.sent[-1]
    assert "КР по вычгему" not in sent.text
    assert "Перенести?" not in sent.text
    assert (await env.ctx.items.get(kr.id)).start_at.day == 7


async def test_a_single_word_item_and_an_exact_title_are_still_found(env):
    """The stricter share must not lose one-word subjects or exact titles."""
    go = await _item(env, "дз по тв", day=9, type=ItemType.DEADLINE, topic="itmo")
    kr = await _kr(env)
    assert [i.id for i in await chat_actions.items_matched(env.ctx, "дз по тв")] == [go.id]
    assert [i.id for i in await chat_actions.items_matched(env.ctx, "КР по вычгему на практике")] == [kr.id]
    assert [i.id for i in await chat_actions.items_matched(env.ctx, "кр по вычгему")] == [kr.id]


# the subject alone names nothing, and a shorter title wholly named by the words is still found
async def test_a_subject_alone_names_no_item(env):
    await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title="КР", subject="Вычислительная геометрия",
                                    status=ItemStatus.ACTIVE, topic="itmo",
                                    start_at=datetime(2026, 10, 8, tzinfo=MSK), all_day=True))
    assert await chat_actions.items_matched(env.ctx, "дз 3 по геометрии") == []


async def test_words_with_an_extra_word_still_find_a_title_they_wholly_name(env):
    for words, title in (("отчёт по практике", "практика"), ("сдать реферат", "реферат по истории"),
                         ("контрольная по матану", "КР матан")):
        item = await _item(env, title, day=12, type=ItemType.DEADLINE, topic="itmo")
        assert [i.id for i in await chat_actions.items_matched(env.ctx, words)] == [item.id], words
        item.status = ItemStatus.DONE
        await env.ctx.items.update(item)


async def test_a_routine_named_with_an_extra_word_is_still_found(env):
    from planner.services.chat_actions.skip import routines_matched
    item = await env.ctx.items.insert(Item(type=ItemType.TASK, title="тренировка", status=ItemStatus.ACTIVE,
                                           topic="summary", meta={"rrule": "FREQ=WEEKLY;BYDAY=FR"}))
    assert [i.id for i in await routines_matched(env.ctx, "тренировку в зале")] == [item.id]
