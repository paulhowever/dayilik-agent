"""Two open items that differ only by their number — «лаба 1 по стате» and «лаба 2 по стате» — and a deed that names
one of them: «сдал лабу 2 по стате» must offer to close лабу 2, «перенеси лабу 2 …» must move
лабу 2. The number is no word to the matcher (chat_actions/done._words drops one-letter words), so without
done.numbers_missed the scores tie and the nearest deadline wins. «убери» (drop) needs every word, numbers exactly."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType
from tests.integration.harness import plain, says

MSK = ZoneInfo("Europe/Moscow")

async def _labs(make_live, numbers):
    live = await make_live()
    live.clock.set(datetime(2026, 10, 13, 11, 0, tzinfo=MSK))
    labs = {}
    for k, n in enumerate(numbers):  # the first is due first: the nearest of a tie
        (labs[n],) = await live.ctx.actions.propose([Item(
            type=ItemType.DEADLINE, title=f"лаба {n} по стате", topic="itmo", status=ItemStatus.ACTIVE,
            start_at=datetime(2026, 10, 20 + 3 * k, 23, 59, tzinfo=MSK))])
    return live, labs


CASES = {  # what he says, the model's action (it names the item in its own words), the question shown
    "done": ("сдал лабу 2 по стате", "done", "лаба 2 стат", "Закрыть?"),
    "move": ("перенеси лабу 2 по стате на пт", "move", "на пт: лаба 2 стат", "Перенести?"),
    "drop": ("удали лабу 2 по стате", "drop", "лаба 2 стат", "Убрать из плана?"),
}


# (the one due first, the one he names)
PAIRS = {"2 of 1 and 2": (1, 2), "1 of 11 and 1": (11, 1), "12 of 11 and 12": (11, 12)}


@pytest.mark.parametrize(("case", "pair"), [pytest.param(c, p, id=f"{c}: {p}") for c in CASES for p in PAIRS])
async def test_a_deed_on_one_of_two_numbered_items_is_offered_for_that_one(make_live, case, pair):
    numbers = PAIRS[pair]
    live, labs = await _labs(make_live, numbers)
    text, kind, arg, question = CASES[case]
    live.gpt.strict("assistant", says("Предлагаю.", action=kind, action_arg=arg.replace("2", str(numbers[1]))))
    async with live.step():
        await live.say(text.replace("2", str(numbers[1])))
    shown = plain(live.last_send().text)
    assert shown.startswith(question) and f"лаба {numbers[1]} по стате" in shown, shown
    async with live.step():
        await live.press_label("✅ Да")
    changed = [n for n, lab in labs.items() if _state(await live.ctx.items.get(lab.id)) != _state(lab)]
    assert changed == [numbers[1]]


def _state(item):
    return item.status, item.start_at
