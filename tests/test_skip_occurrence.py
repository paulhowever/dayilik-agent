"""One occurrence of a routine skipped or moved by words in «бот» («в пт тренировки не будет», «тренировка в чт
вместо пт»): the series lives on, that day is gone, a move adds a one-off on the new day; only on «Да», undone by
/undo."""

from datetime import date, datetime

from planner.models import Item, ItemStatus, ItemType
from planner.services import agenda, chat_actions
from tests import test_capture
from tests.test_asks_phase3 import yes_no
from tests.test_capture import MSK, says, send

env = test_capture.env

RULE = "FREQ=WEEKLY;BYDAY=WE,FR,SU"


async def _training(env, **meta):
    return await env.ctx.items.insert(Item(
        type=ItemType.EVENT, title="тренировка", topic="gym", status=ItemStatus.ACTIVE,
        start_at=datetime(2026, 10, 14, 19, 0, tzinfo=MSK), end_at=datetime(2026, 10, 14, 20, 30, tzinfo=MSK),
        meta={"rrule": RULE, "routine": True, **meta}))


def skip(arg, text="Предлагаю отменить"):
    return says(text, action="skip", action_arg=arg)


async def test_a_skipped_day_is_not_an_occurrence(env):
    item = await _training(env, skip=["2026-10-21"])
    days = agenda.occurrences(env.ctx, item, date(2026, 10, 16), date(2026, 10, 24))
    assert days == [date(2026, 10, 16), date(2026, 10, 18), date(2026, 10, 23)]


def test_the_model_s_words_are_checked():
    assert chat_actions.normalize("skip", "тренировка: пт") == chat_actions.Proposed("skip", "пт - тренировка")
    assert chat_actions.normalize("skip", "тренировка: пятница -> четверг") == chat_actions.Proposed(
        "skip", "пт чт тренировка")
    assert chat_actions.normalize("skip", "тренировка: 23.10 → 22.10") == chat_actions.Proposed(
        "skip", "23.10 22.10 тренировка")
    assert chat_actions.normalize("skip", "тренировка") is None
    assert chat_actions.normalize("skip", ": пт") is None
    assert chat_actions.normalize("skip", "тренировка: когда-нибудь") is None


async def test_skip_one_training_only_on_yes_and_undo_brings_it_back(env):
    item = await _training(env)
    env.llm.responses["assistant"] = skip("тренировка: ср", text="Отменил")
    await send(env, "в ср тренировки не будет", msg_id=501)
    sent = env.tg.sent[-1]
    assert sent.text == "<b>Отменить?</b> тренировка · ср, 21 окт, 19:00" and "Отменил" not in sent.text
    assert (await env.ctx.items.get(item.id)).meta.get("skip") is None  # nothing before «Да»
    assert "отменил" in await chat_actions.resolve(env.ctx, yes_no(sent), True)
    saved = await env.ctx.items.get(item.id)
    assert saved.meta["skip"] == ["2026-10-21"] and saved.meta["rrule"] == RULE and saved.is_open
    assert date(2026, 10, 21) not in agenda.occurrences(env.ctx, saved, date(2026, 10, 19), date(2026, 10, 26))
    await env.ctx.actions.undo()
    assert (await env.ctx.items.get(item.id)).meta.get("skip") is None


async def test_move_one_training_skips_its_day_and_adds_a_one_off(env):
    item = await _training(env)
    env.llm.responses["assistant"] = skip("тренировка: пт -> чт", text="Предлагаю перенести")
    await send(env, "тренировка в чт вместо пт", msg_id=502)
    sent = env.tg.sent[-1]
    assert sent.text == "<b>Перенести?</b> тренировка · пт, 16 окт, 19:00 → чт, 22 окт"
    await chat_actions.resolve(env.ctx, yes_no(sent), True)
    assert (await env.ctx.items.get(item.id)).meta["skip"] == ["2026-10-16"]
    (one,) = [i for i in await env.ctx.items.open_items() if i.id != item.id]
    assert (one.title, one.topic, one.type, one.meta.get("rrule")) == ("тренировка", "gym", ItemType.EVENT, None)
    assert one.start_at == datetime(2026, 10, 22, 19, 0, tzinfo=MSK) and one.end_at == datetime(
        2026, 10, 22, 20, 30, tzinfo=MSK)
    await env.ctx.actions.undo()  # one «Да», one group: both go back
    assert (await env.ctx.items.get(item.id)).meta.get("skip") is None
    assert (await env.ctx.items.get(one.id)).status != ItemStatus.ACTIVE


async def test_a_day_without_that_training_or_no_routine_is_said_so(env):
    await _training(env)
    env.llm.responses["assistant"] = skip("тренировка: вт")
    await send(env, "во вт тренировки не будет", msg_id=503)
    assert env.tg.sent[-1].text == "Во вт, 20 окт «тренировка» и так нет." and env.tg.sent[-1].kb is None
    env.llm.responses["assistant"] = skip("бассейн: ср")
    await send(env, "в ср бассейна не будет", msg_id=504)
    assert env.tg.sent[-1].text.startswith("Не нашёл повторяющегося «бассейн»") and env.tg.sent[-1].kb is None


def test_the_prompt_names_the_skip_action():
    part = chat_actions.prompt_part()
    assert "- skip —" in part and "«тренировка: пт -> чт»" in part


def test_the_calendar_leaves_a_skipped_day_out_of_the_series():
    from planner.cal.busy import build_busy_ics
    from planner.cal.ical import build_ics

    item = Item(type=ItemType.EVENT, title="тренировка", topic="gym", status=ItemStatus.ACTIVE,
                start_at=datetime(2026, 10, 14, 19, 0, tzinfo=MSK), end_at=datetime(2026, 10, 14, 20, 30, tzinfo=MSK),
                meta={"rrule": RULE, "skip": ["2026-10-16", "2026-10-21"]}, uid="u1")
    now = datetime(2026, 10, 16, 9, 0, tzinfo=MSK)
    for ics in (build_ics(item, description="", now=now), build_busy_ics(item, now=now)):
        assert "EXDATE;TZID=Europe/Moscow:20261016T190000,20261021T190000" in ics.replace("\r\n ", "")


async def test_a_move_onto_a_day_the_series_already_has_is_said_so(env):
    item = await _training(env)
    env.llm.responses["assistant"] = skip("тренировка: пт -> ср", text="Предлагаю")
    await send(env, "тренировку с пт на ср", msg_id=505)
    sent = env.tg.sent[-1]
    assert sent.text == "В ср, 21 окт «тренировка» и так есть." and sent.kb is None
    assert (await env.ctx.items.get(item.id)).meta.get("skip") is None
    assert [i.id for i in await env.ctx.items.open_items()] == [item.id]


async def test_a_second_yes_on_a_day_already_off_says_so(env):
    item = await _training(env)
    for n in (506, 507):  # two proposals for the same day, both answered «Да»
        env.llm.responses["assistant"] = skip("тренировка: пт -> чт")
        await send(env, "тренировка в чт вместо пт", msg_id=n)
    first, second = [s for s in env.tg.sent if s.kb is not None][-2:]
    assert "перенёс" in await chat_actions.resolve(env.ctx, yes_no(first), True)
    assert await chat_actions.resolve(env.ctx, yes_no(second), True) == "<i>уже снято</i>"
    assert len([i for i in await env.ctx.items.open_items() if i.id != item.id]) == 1  # one one-off, not two
