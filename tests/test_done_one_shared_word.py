"""Of a two-word title one shared word must not pick another deed: «купить молоко» → «купить хлеб», «позвонить маме» →
«позвонить врачу», «отчёт по истории» → «реферат по истории», «написать по практике» → «КР по практике» (score 0.503–
0.507). The words that miss must not name the deed itself: «сдать реферат» still finds «реферат по истории» (only
what it is about, «по истории», is unsaid), «отчёт по практике» still finds «практика»."""

from datetime import datetime

import pytest

from planner.models import Item, ItemStatus, ItemType
from planner.services import chat_actions
from planner.services.chat_actions.skip import routines_matched
from tests import test_capture
from tests.test_asks_phase3 import _item
from tests.test_capture import MSK

env = test_capture.env

WRONG = [("купить молоко", "купить хлеб", None), ("позвонить маме", "позвонить врачу", None),
         ("отчёт по истории", "реферат по истории", None), ("написать по практике", "КР по практике", "Дифгем"),
         ("отчёт по истории", "отчёт по практике", None),
         # a one-letter preposition of the words («к», «в») marks what they are about too
         ("записаться к стоматологу", "записаться к врачу", None), ("сходить к врачу", "сходить в зал", None)]


@pytest.mark.parametrize(("words", "title", "subject"), WRONG)
async def test_one_shared_word_of_a_two_word_title_names_no_item(env, words, title, subject):
    await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title=title, subject=subject, status=ItemStatus.ACTIVE,
                                    topic="itmo", start_at=datetime(2026, 10, 12, tzinfo=MSK), all_day=True))
    assert await chat_actions.items_matched(env.ctx, words) == []


@pytest.mark.parametrize(("words", "title", "subject"), WRONG)
async def test_no_close_or_move_card_on_another_deed(env, words, title, subject):
    await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title=title, subject=subject, status=ItemStatus.ACTIVE,
                                    topic="itmo", start_at=datetime(2026, 10, 12, tzinfo=MSK), all_day=True))
    for proposed in (chat_actions.Proposed("done", words), chat_actions.normalize("move", f"на 20.10: {words}")):
        assert proposed is not None
        prep = await chat_actions.prepare(env.ctx, proposed, words)
        assert prep.proposed is None, (proposed.kind, prep.closing)


async def test_a_routine_is_not_named_by_one_shared_word_of_two(env):
    await env.ctx.items.insert(Item(type=ItemType.TASK, title="позвонить врачу", status=ItemStatus.ACTIVE,
                                    topic="summary", meta={"rrule": "FREQ=WEEKLY;BYDAY=FR"}))
    assert await routines_matched(env.ctx, "позвонить маме") == []
    await env.ctx.items.insert(Item(type=ItemType.TASK, title="тренировка в зале", status=ItemStatus.ACTIVE,
                                    topic="summary", meta={"rrule": "FREQ=WEEKLY;BYDAY=TU"}))
    assert await routines_matched(env.ctx, "тренировку в бассейне") == []


async def test_the_partial_names_of_57_still_find_their_deed(env):
    for words, title in (("сдать реферат", "реферат по истории"), ("отчёт по практике", "практика"),
                         ("контрольная по матану", "КР матан")):
        item = await _item(env, title, day=12, type=ItemType.DEADLINE, topic="itmo")
        assert [i.id for i in await chat_actions.items_matched(env.ctx, words)] == [item.id], words
        item.status = ItemStatus.DONE
        await env.ctx.items.update(item)
    gym = await env.ctx.items.insert(Item(type=ItemType.TASK, title="тренировка", status=ItemStatus.ACTIVE,
                                          topic="summary", meta={"rrule": "FREQ=WEEKLY;BYDAY=FR"}))
    assert [i.id for i in await routines_matched(env.ctx, "тренировку в зале")] == [gym.id]
