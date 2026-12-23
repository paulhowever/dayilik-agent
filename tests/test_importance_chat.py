"""Importance in the chat: words in «бот» about a deed already in the plan change its level with
«Да»; «что важного / что горит» is answered by code, without the model; the assistant's plan lines carry the level."""

from __future__ import annotations

from datetime import datetime

import pytest

from planner.models import Item, ItemStatus, ItemType
from planner.services import assistant, chat_actions
from planner.services.chat_actions import level
from planner.text import importance
from tests.test_asks_phase3 import _item
from tests.test_capture import asked, env, send  # noqa: F401  (env: the fixture)
from tests.test_runs_instance import tenant_of


@pytest.mark.parametrize(("text", "words", "said"), [
    ("отчёт теперь важный", "отчёт", importance.HIGH),
    ("отчёт теперь не горит", "отчёт", importance.LOW),
    ("лаба по стате уже не важна", "лаба по стате", importance.LOW),
    ("отчёт — теперь обычное", "отчёт", ""),
    ("сделай отчёт важным", "отчёт", importance.HIGH),
    ("пометь отчёт неважным", "отчёт", importance.LOW),
])
def test_level_words_are_read_by_code(text, words, said):
    assert level.asked(text) == (words, said)


@pytest.mark.parametrize("text", [
    "важно: отчёт до пт",  # a new deed with its level, not a change
    "отчёт до пт, срочно",
    "что важного на неделе?",
    "почему отчёт важный",
    "теперь важный",
    "ну это уже не важно",  # talk, not a deed
    "да всё уже не горит",
])
def test_other_messages_are_no_level_change(text):
    assert level.asked(text) is None


async def test_a_deed_becomes_high_on_yes_and_undo_returns_the_old_level(env):  # noqa: F811
    item = await _item(env, "отчёт по практике", day=21, type=ItemType.DEADLINE, importance=importance.LOW)
    await send(env, "отчёт теперь важный", msg_id=401)
    sent = env.tg.sent[-1]
    assert sent.text.startswith("<b>Пометить важным?</b> отчёт по практике"), sent.text
    assert not asked(env)  # the code, not the model
    assert (await env.ctx.items.get(item.id)).meta.get(importance.KEY) == importance.LOW  # nothing before «Да»
    yes = next(b for b in sent.buttons() if b.endswith(":y"))
    said = await chat_actions.resolve(env.ctx, int(yes.split(":")[1]), True)
    assert (await env.ctx.items.get(item.id)).meta.get(importance.KEY) == importance.HIGH, said
    await env.ctx.actions.undo()
    assert (await env.ctx.items.get(item.id)).meta.get(importance.KEY) == importance.LOW


async def test_ordinary_takes_the_key_off(env):  # noqa: F811
    item = await _item(env, "отчёт", day=21, importance=importance.HIGH)
    await send(env, "отчёт теперь обычное", msg_id=402)
    yes = next(b for b in env.tg.sent[-1].buttons() if b.endswith(":y"))
    await chat_actions.resolve(env.ctx, int(yes.split(":")[1]), True)
    assert importance.KEY not in (await env.ctx.items.get(item.id)).meta


async def test_two_deeds_of_one_name_give_a_choice_by_buttons(env):  # noqa: F811
    first = await _item(env, "отчёт по практике", day=21)
    second = await _item(env, "отчёт по физре", day=23)
    await send(env, "отчёт теперь важный", msg_id=403)
    sent = env.tg.sent[-1]
    assert sent.text.startswith("<b>Какой пометить важным?</b>"), sent.text
    buttons = sent.buttons()
    assert len(buttons) == 2 and all(b.endswith(":y") for b in buttons), buttons
    await chat_actions.resolve(env.ctx, int(buttons[1].split(":")[1]), True)
    assert importance.KEY not in (await env.ctx.items.get(first.id)).meta
    assert (await env.ctx.items.get(second.id)).meta.get(importance.KEY) == importance.HIGH


@pytest.mark.parametrize("said", ["отчёт теперь важный", "это дело уже не важно", "мама уже не горит",
                                  "сегодня стало важно", "сделай мне чай обычный"])
async def test_no_deed_of_the_words_is_the_models_question(env, said):  # noqa: F811
    await _item(env, "купить воду", day=21)
    await send(env, said, msg_id=404)
    assert asked(env), env.tg.sent[-1].text  # no dead end: the model answers
    assert not env.tg.sent[-1].text.startswith("Не нашёл"), env.tg.sent[-1].text


async def test_a_fuzzy_match_is_no_card(env):  # noqa: F811  no unrelated deed behind «Да»
    await _item(env, "отчёт по практике", day=21)
    assert await level.card(env.ctx, "отчёт по физре", importance.HIGH) is None


async def test_one_choice_pressed_closes_the_others(env):  # noqa: F811
    first = await _item(env, "отчёт по практике", day=21)
    second = await _item(env, "отчёт по физре", day=23)
    await send(env, "отчёт теперь важный", msg_id=410)
    buttons = env.tg.sent[-1].buttons()
    await chat_actions.resolve(env.ctx, int(buttons[0].split(":")[1]), True)
    said = await chat_actions.resolve(env.ctx, int(buttons[1].split(":")[1]), True)
    assert said == "<i>уже решено</i>", said
    assert (await env.ctx.items.get(first.id)).meta.get(importance.KEY) == importance.HIGH
    assert importance.KEY not in (await env.ctx.items.get(second.id)).meta


async def test_more_matches_than_buttons_are_counted(env):  # noqa: F811
    for n, day in enumerate((21, 22, 23, 24, 25)):
        await _item(env, f"отчёт номер {'абвгд'[n]}", day=day)
    text, kb = await level.card(env.ctx, "отчёт", importance.HIGH)
    assert len(kb.inline_keyboard) == level.CHOICES and "ещё 2 — уточни название" in text, text


@pytest.mark.parametrize("asked_", ["что горит сегодня", "что важного на неделе?"])
async def test_overdue_high_deeds_come_first(env, asked_):  # noqa: F811
    await _item(env, "отчёт по практике", day=10, type=ItemType.DEADLINE, importance=importance.HIGH)
    await _item(env, "экзамен по стате", day=16, importance=importance.HIGH)
    await send(env, asked_, msg_id=411)
    text = env.tg.sent[-1].text
    assert "<b>Просрочено</b>" in text and "отчёт по практике" in text, text
    assert text.index("отчёт по практике") < text.index("экзамен по стате"), text


async def test_a_deed_started_before_today_and_not_ended_is_today(env):  # noqa: F811
    from datetime import datetime as dt

    item = await _item(env, "практика", importance=importance.HIGH)
    await env.ctx.items.update(item.copy(start_at=dt(2026, 10, 14, tzinfo=env.clock.tz),
                                         end_at=dt(2026, 10, 18, tzinfo=env.clock.tz), all_day=True))
    text = await level.important_text(env.ctx, "today")
    assert "практика" in text and "Просрочено" not in text, text


async def test_what_is_important_this_week_is_answered_by_code(env):  # noqa: F811
    await _item(env, "отчёт по практике", day=21, type=ItemType.DEADLINE, importance=importance.HIGH)
    await _item(env, "экзамен по стате", day=18, importance=importance.HIGH)
    await _item(env, "купить воду", day=17)  # ordinary: not listed
    await _item(env, "доклад", day=30, importance=importance.HIGH)  # past the 7 days
    await _item(env, "разобрать загрузки", day=19, importance=importance.LOW)
    await send(env, "что важного на неделе?", msg_id=405)
    text = env.tg.sent[-1].text
    assert not env.llm.calls, env.llm.calls
    assert "экзамен по стате" in text and "отчёт по практике" in text, text
    assert text.index("экзамен по стате") < text.index("отчёт по практике"), text  # by date
    for absent in ("купить воду", "доклад", "разобрать загрузки"):
        assert absent not in text, text


async def test_what_burns_today_is_only_today(env):  # noqa: F811
    await _item(env, "отчёт сегодня", day=16, importance=importance.HIGH)
    await _item(env, "отчёт завтра", day=17, importance=importance.HIGH)
    await send(env, "что горит сегодня", msg_id=406)
    text = env.tg.sent[-1].text
    assert "отчёт сегодня" in text and "отчёт завтра" not in text, text
    assert not env.llm.calls


async def test_undated_high_deeds_are_listed_only_as_dd_lists_them(env):  # noqa: F811
    await _item(env, "написать научнику", importance=importance.HIGH)
    await send(env, "что важного на неделе?", msg_id=407)
    week = env.tg.sent[-1].text
    assert "📝 <b>Без даты</b>" in week and "написать научнику" in week, week
    await send(env, "что важного сегодня?", msg_id=408)
    assert "написать научнику" not in env.tg.sent[-1].text  # a day's question is about the day


async def test_nothing_important_says_how_to_mark(env):  # noqa: F811
    await send(env, "что важного на неделе", msg_id=409)
    assert "Важного" in env.tg.sent[-1].text and not env.llm.calls


async def test_the_assistants_plan_line_carries_the_level(env):  # noqa: F811
    high = await _item(env, "отчёт", day=21, importance=importance.HIGH)
    low = await _item(env, "разобрать загрузки", day=22, importance=importance.LOW)
    plain = await _item(env, "купить воду", day=23)
    assert assistant._line(env.ctx, high).endswith("· важное")
    assert assistant._line(env.ctx, low).endswith("· не горит")
    assert "важн" not in assistant._line(env.ctx, plain) and "горит" not in assistant._line(env.ctx, plain)


async def test_a_guest_changes_the_level_in_his_own_base(env, tmp_path):  # noqa: F811
    guest = await tenant_of(env.ctx, tmp_path)
    try:
        mine = await env.ctx.items.insert(Item(type=ItemType.TASK, title="отчёт", status=ItemStatus.ACTIVE,
                                               topic="summary"))
        his = await guest.items.insert(Item(type=ItemType.TASK, title="отчёт", status=ItemStatus.ACTIVE,
                                            topic="summary", start_at=datetime(2026, 10, 18, tzinfo=env.clock.tz)))
        text, kb = await level.card(guest, "отчёт", importance.HIGH)
        assert text.startswith("<b>Пометить важным?</b>") and kb is not None, text
        yes = next(b.callback_data for b in kb.inline_keyboard[0] if (b.callback_data or "").endswith(":y"))
        await chat_actions.resolve(guest, int(yes.split(":")[1]), True)
        assert (await guest.items.get(his.id)).meta.get(importance.KEY) == importance.HIGH
        assert importance.KEY not in (await env.ctx.items.get(mine.id)).meta
        assert "отчёт" in await level.important_text(guest, "week")
    finally:
        await guest.db.close()
