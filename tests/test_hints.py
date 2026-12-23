"""The hint engine: a line riding on a message the bot sends
anyway, each once in his life, at most 1 a day and 3 a week, with one switch (`hints`). The three first-day hints
moved onto it under their old keys."""

from datetime import timedelta

import pytest

from planner.bot.handlers_core import settings_answer
from planner.services import hints
from planner.settings import REGISTRY, editable_keys, kind_of
from tests.fakes import make_env
from tests.test_runs_instance import tenant_of


def record(n: int, **kw) -> hints.Discover:
    return hints.Discover(f"state:hint:t{n}", f"подсказка {n}", kw.pop("where", "receipt"), **kw)


@pytest.fixture
async def env(db, clock, tmp_path):
    return await make_env(db, clock, data_dir=str(tmp_path))


@pytest.fixture
async def guest(env, tmp_path):
    t = await tenant_of(env.ctx, tmp_path)
    yield t
    await t.db.close()


def next_day(clock, days: int = 1) -> None:
    clock.set(clock.now() + timedelta(days=days))


async def receipt(ctx, text: str = "") -> str:
    return await hints.offer(ctx, "receipt", hints.Occasion(text))


async def test_each_record_shows_once_in_its_place(env, clock):
    env.ctx.discover[:] = [record(1), record(2, where="answer")]
    assert await receipt(env.ctx) == "подсказка 1"
    next_day(clock)
    assert await receipt(env.ctx) == ""
    assert await hints.offer(env.ctx, "answer", hints.Occasion()) == "подсказка 2"


async def test_one_a_day(env, clock):
    env.ctx.discover[:] = [record(1), record(2)]
    assert await receipt(env.ctx) == "подсказка 1"
    assert await receipt(env.ctx) == ""
    next_day(clock)
    assert await receipt(env.ctx) == "подсказка 2"


async def test_the_fourth_in_a_week_waits_for_the_week_to_pass(env, clock):
    env.ctx.discover[:] = [record(n) for n in range(1, 5)]
    for n in (1, 2, 3):
        assert await receipt(env.ctx) == f"подсказка {n}"
        next_day(clock)
    for _ in range(4):  # days 4–7 of the first one's week
        assert await receipt(env.ctx) == ""
        next_day(clock)
    assert await receipt(env.ctx) == "подсказка 4"  # day 8


async def test_the_limit_is_each_persons_own(env, guest):
    env.ctx.discover[:] = [record(1)]
    guest.discover[:] = [record(1)]
    assert await receipt(env.ctx) == "подсказка 1"
    assert await receipt(guest) == "подсказка 1"


async def test_a_trigger_picks_the_occasion(env):
    async def about_labs(_ctx, event: hints.Occasion) -> bool:
        return "лаба" in event.text

    env.ctx.discover[:] = [record(1, trigger=about_labs)]
    assert await receipt(env.ctx, "купить хлеб") == ""
    assert await receipt(env.ctx, "лаба в пт") == "подсказка 1"


async def test_a_broken_trigger_never_breaks_the_message_it_rides_on(env):
    async def broken(_ctx, _event) -> bool:
        raise RuntimeError("boom")

    env.ctx.discover[:] = [record(1, trigger=broken), record(2)]
    assert await receipt(env.ctx) == "подсказка 2"


async def test_used_suppresses_the_record_and_spends_nothing(env):
    env.ctx.discover[:] = [record(1), record(2)]
    await hints.used(env.ctx, "state:hint:t1")
    assert await receipt(env.ctx) == "подсказка 2"


async def test_taken_back_it_is_still_his(env):
    env.ctx.discover[:] = [record(1)]
    assert await receipt(env.ctx) == "подсказка 1"
    await hints.take_back(env.ctx, "state:hint:t1")
    assert await receipt(env.ctx) == "подсказка 1"  # neither shown nor counted for the day


async def test_the_switch_turns_every_hint_off(env):
    env.ctx.discover[:] = [record(1)]
    await settings_answer(env.ctx, "hints off")
    assert await receipt(env.ctx) == ""
    await settings_answer(env.ctx, "hints on")
    assert await receipt(env.ctx) == "подсказка 1"  # nothing was spent while off


def test_the_switch_is_a_setting_on_by_default():
    assert "hints" in editable_keys()
    spec = REGISTRY["hints"]
    assert spec.default is True and kind_of(spec) == "flag" and spec.title and spec.doc


async def test_the_first_day_hints_are_core_records_under_their_old_keys(env):
    assert [(d.key, d.text, d.where) for d in env.ctx.discover if d.first_day] == [
        ("state:hint_undated", hints.UNDATED, "receipt"),
        ("state:hint_receipt", hints.FIRST_RECEIPT, "receipt"),
        ("state:hint_answer", hints.FIRST_ANSWER, "answer"),
        ("state:hint_empty_morning", hints.EMPTY_MORNING, "empty_morning")]


async def test_the_host_never_gets_a_guests_first_day_but_gets_the_rest(env, guest):
    env.ctx.discover.append(record(1))
    assert await receipt(env.ctx) == "подсказка 1"  # occasion hints share the same limit
    assert await receipt(guest) == hints.FIRST_RECEIPT


async def test_a_hint_seen_before_the_engine_is_not_seen_again(guest):
    await guest.kv.set("state:hint_receipt", True)
    assert await receipt(guest) == ""
    assert await hints.offer(guest, "answer", hints.Occasion()) == hints.FIRST_ANSWER  # nothing spent on the old one


async def test_a_guest_with_the_switch_off_gets_no_line(guest):
    await guest.kv.set("hints", False)
    for where in ("receipt", "answer", "empty_morning"):
        assert await hints.offer(guest, where, hints.Occasion()) == ""


async def test_two_events_at_once_show_one_hint_once(env):
    """Two messages handled at once must not both find the hint unshown and show it."""
    import asyncio

    async def slow(_ctx, _event) -> bool:
        await asyncio.sleep(0)
        return True

    env.ctx.discover[:] = [record(1, trigger=slow)]
    lines = await asyncio.gather(receipt(env.ctx), receipt(env.ctx))
    assert sorted(lines) == ["", "подсказка 1"]


async def test_taking_back_a_first_day_hint_leaves_the_days_limited_one_counted(guest):
    """Taking back the first day's hint on the day a limited one showed keeps that one in the count."""
    guest.discover.append(record(1))
    assert await receipt(guest) == hints.FIRST_RECEIPT
    guest.discover[:] = [record(1), *(d for d in guest.discover if d.first_day)]
    assert await receipt(guest) == "подсказка 1"
    assert await hints.offer(guest, "empty_morning", hints.Occasion()) == hints.EMPTY_MORNING
    await hints.take_back(guest, "state:hint_empty_morning")
    guest.discover.append(record(2))
    assert await receipt(guest) == ""  # one limited hint a day: «подсказка 1» still counts


def test_a_guest_turns_hints_off_himself():
    from planner.packs import guest_setting_keys
    from planner.text import guest_settings
    assert "hints" in guest_setting_keys()
    assert "hints" in guest_settings.DOCS and "hints" in guest_settings.EXAMPLES


# the truth about an undated deed, once, under a guest's first such receipt
def deed(day=None, kind=None):
    from datetime import datetime, time

    from planner.models import Item, ItemType
    start = datetime.combine(day, time(0)) if day is not None else None
    return Item(type=kind or ItemType.TASK, title="купить молоко", start_at=start, all_day=start is not None)


async def test_a_guests_first_undated_deed_gets_the_truth_and_not_that_waits(guest):
    undated = hints.Occasion("купить молоко", (deed(),))
    assert await hints.offer(guest, "receipt", undated) == hints.UNDATED
    assert await hints.offer(guest, "receipt", undated) == hints.FIRST_RECEIPT  # «Не то» under the next receipt
    assert await hints.offer(guest, "receipt", undated) == ""  # once in his life


async def test_a_dated_deed_or_a_note_never_calls_the_undated_line(guest, clock):
    assert await hints.offer(guest, "receipt", hints.Occasion("", (deed(clock.today()),))) == hints.FIRST_RECEIPT
    from planner.models import ItemType
    assert await hints.offer(guest, "receipt", hints.Occasion("", (deed(kind=ItemType.NOTE),))) == ""
    assert await hints.offer(guest, "receipt", hints.Occasion("", (deed(),))) == hints.UNDATED


async def test_the_owner_never_gets_the_undated_line(env):
    assert await hints.offer(env.ctx, "receipt", hints.Occasion("", (deed(),))) == ""


def test_the_undated_line_promises_no_reminder_and_its_examples_read_as_a_day(clock):
    from planner.services.capture_edits import _when
    assert "Без срока сам не напомню." in hints.UNDATED and "напомню" not in hints.UNDATED.replace("не напомню", "")
    for said in ("в пятницу", "завтра"):
        assert f"«{said}»" in hints.UNDATED
        day, _ = _when(said, clock.today()) or (None, None)
        assert day is not None and day > clock.today()


def test_the_empty_morning_line_says_what_the_morning_holds():
    assert hints.EMPTY_MORNING == "Утро: на сегодня ничего со сроком. Напиши дело с датой — пришлю его в утре."


async def test_a_receipt_of_several_items_never_calls_the_undated_line(guest, clock):
    """A reply to a receipt of several items changes none (capture_edits MANY_HINT), so «ответь «в
    пятницу»» would burn his one line on a promise the reply cannot keep."""
    assert await hints.offer(guest, "receipt", hints.Occasion("", (deed(), deed()))) == hints.FIRST_RECEIPT
    assert await hints.offer(guest, "receipt", hints.Occasion("", (deed(clock.today()), deed()))) == ""
    assert await hints.offer(guest, "receipt", hints.Occasion("", (deed(),))) == hints.UNDATED  # still his
