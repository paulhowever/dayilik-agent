"""A reply with no button is held against the plan (services/plan_check, guards.unlike_the_plan): when he asked for a
change, or the reply says or offers one, and the base is as it was, one line that is always true goes under the reply.
The reply itself is never thrown away here; news, a wish and any other talk get no line."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType
from planner.services import assistant
from tests.fakes import CHAT, make_env, make_msg
from tests.test_capture import NONE

MSK = ZoneInfo("Europe/Moscow")


@pytest.fixture
async def env(db, clock, tmp_path):
    env = await make_env(db, clock, data_dir=str(tmp_path))  # Friday 16.10
    for title, kind, day, rule in (("лаба по акустике", ItemType.DEADLINE, 20, ""),
                                   ("полить кактус", ItemType.TASK, 21, ""),
                                   ("репетиция хора", ItemType.EVENT, 21, "FREQ=WEEKLY;BYDAY=WE"),
                                   ("купить лампочки", ItemType.TASK, None, "")):
        await env.ctx.items.insert(Item(
            type=kind, title=title, topic="itmo", status=ItemStatus.ACTIVE, all_day=day is not None,
            start_at=datetime(2026, 10, day, tzinfo=MSK) if day else None, meta={"rrule": rule} if rule else {}))
    return env


async def told(env, said: str, text: str) -> str:
    env.llm.responses["assistant"] = lambda content: {**NONE, "text": text}
    msg = make_msg(said, 501, topic="bot", thread_id=90)
    await assistant.reply(env.ctx, said, chat_id=CHAT, thread_id=90, reply_to=501, msg=msg)
    return env.tg.sent[-1].text


LINE = "План этим сообщением не менял."


@pytest.mark.parametrize("said, text", [
    # he tells the bot to change an item of the plan
    ("перенеси лабу по акустике на пятницу", "Лаба по акустике стоит на пятницу."),
    ("не успеваю лабу по акустике, поставь на пятницу", "Хорошо, будет в пятницу."),
    ("перенеси лабу по акустике на пятницу", "Такой лабы в плане нет."),
    ("закрой лабу по акустике", "Лаба по акустике больше не висит."),
    ("убери лабу по акустике", "В плане больше нет: лаба по акустике."),
    ("поменяй срок лабы по акустике на 25 октября", "Срок лабы по акустике — 25 октября."),
    # the reply itself offers a change in words alone, or says that it made one
    ("лабу по акустике сдвинули на пятницу", "Предлагаю перенести лабу по акустике на пятницу."),
    ("в субботу пересадить фикус", "Предлагаю добавить дело: пересадить фикус."),
    ("в среду репетиции хора не будет", "Вычеркнул репетицию хора."),
    ("убери экскурсию", "Вычеркнул экскурсию."),
    ("убери лабу", "Вычеркнула."),
    ("убери лабу", "Ок, передвинула на 27.10."),
])
async def test_a_change_passed_over_is_told_under_the_reply(env, said, text):
    """The line names no item and no day, so it cannot contradict a reply that is true."""
    assert await told(env, said, text) == f"{text}\n\n{LINE}"


@pytest.mark.parametrize("text", ["Понял, жду.", "Нашёл в плане две лабы: на 20.10 и на 24.10.",
                                  "Не отменил: лаба на 20.10.", "Дела на завтра: лаба.", "Был такой пункт.",
                                  "Сначала сдай эссе, потом решим.", "Осталась одна лаба.", "Финал в субботу.",
                                  "Вокзал далеко, выезжай раньше.", "Появилась пара в среду.",
                                  "Посмотрел: лаба на месте."])
async def test_a_verb_of_reading_claims_nothing(env, text):
    assert await told(env, "убери лабу", text) == text


@pytest.mark.parametrize("said, text", [
    ("лабу по акустике сдал", "Поздравляю, одной заботой меньше!"),
    ("кактус полил", "Отлично, растёт!"),
    ("репетиция хора прошла", "Рад слышать!"),
    ("репетицию хора отменили", "Ну и отдохни."),
    ("завтра сяду за лабу по акустике", "Сил тебе!"),
    ("хочу лабу по акустике сегодня", "Начни с введения."),
    ("завтра лаба по акустике", "Удачи!"),
    ("лаба по акустике готова", "Отлично, осталось сдать."),
    ("сделай перевод: перенеси лабу по акустике на среду", "Move the acoustics lab to Wednesday."),
    ("сократи: убери лабу по акустике из списка", "Убери лабу."),
    ("поставь себя на моё место", "Попробовал: тяжело."),
    ("препод сказал «перенеси лабу по акустике»", "Строго он."),
])
async def test_news_a_wish_and_a_text_get_no_line(env, said, text):
    assert await told(env, said, text) == text


def _event(title: str, day: int, **more) -> Item:
    return Item(type=ItemType.EVENT, title=title, topic="itmo", status=ItemStatus.ACTIVE,
                start_at=datetime(2026, 10, day, 12, tzinfo=MSK), **more)


@pytest.mark.parametrize("items, said, text", [
    # two of one name, the first gone by and still open
    ([_event("встреча с куратором", 14), _event("встреча с куратором", 21)],
     "перенеси встречу с куратором на среду", "Встреча с куратором уже стоит на среду, 21 октября."),
    ([_event("встреча с куратором", 19), _event("встреча с куратором", 22)],
     "перенеси встречу с куратором на четверг", "Встреча с куратором уже стоит на четверг, 22 октября."),
    # one name inside another
    ([_event("обзор статьи", 20), _event("доклад на обзор статьи", 21)],
     "перенеси доклад на обзор статьи на среду", "Доклад на обзор статьи и так в среду, 21 октября."),
    # one day of a series moved: the moved one is an item of its own
    ([_event("кружок по лепке", 17, meta={"rrule": "FREQ=WEEKLY;BYDAY=SA", "skip": ["2026-10-17"]}),
      _event("кружок по лепке", 18)],
     "перенеси кружок по лепке на воскресенье", "Кружок по лепке в воскресенье, 18 октября."),
    # any day of a long event
    ([_event("поход", 20, end_at=datetime(2026, 10, 23, 12, tzinfo=MSK))],
     "поставь поход на четверг", "Поход идёт и в четверг."),
])
async def test_no_line_when_any_item_of_the_name_stands_where_the_reply_says(env, items, said, text):
    for item in items:
        await env.ctx.items.insert(item)
    assert await told(env, said, text) == text


async def test_the_line_is_remembered_with_the_reply(env):
    await told(env, "убери купить лампочки", "Отлично, минус одно дело!")
    assert "не менял" in (await assistant._history(env.ctx, CHAT, 90))[-1][1]


@pytest.mark.parametrize("said, text", [
    ("перенеси лабу по акустике на пятницу", "Лаба по акустике стоит на вторник, 20 октября."),  # the true day
    ("перенеси лабу по акустике на пятницу", "Не могу: нажми «Да» под прошлым предложением."),
    ("перенеси лабу по акустике на пятницу", "На эту пятницу или на следующую?"),
    ("закрой лабу по акустике", "Она ещё не сдана, дата прежняя."),
    ("убери экскурсию", "Экскурсии в плане нет."),
    ("закрой лабу по ботанике", "Лабы по ботанике в плане нет, есть по акустике."),
    ("в субботу полить кактус", "Полить кактус у тебя в плане на среду."),
    ("когда лаба по акустике?", "Лаба по акустике стоит на вторник."),
    ("что у меня в пятницу?", "На пятницу ничего нет."),
    ("как лучше полить кактус?", "Полить кактус лучше утром, раз в две недели."),
    ("волнуюсь перед лабой по акустике", "Лаба по акустике пройдёт хорошо, ты готовился."),
    ("завтра экзамен, страшно", "Выспись, это важнее повторения."),
    ("устал сегодня", "Отдохни, дела подождут."),
    ("спасибо, с фикусом разобрался", "Здорово, фикус скажет спасибо!"),
    # it stands on the day he names already
    ("перенеси лабу по акустике на вторник", "Лаба по акустике уже стоит на вторник, 20 октября."),
    ("перенеси лабу по акустике на вторник", "Она и так на вторник."),
    ("поставь лабу по акустике на 20.10", "Уже так: 20.10."),
    ("перенеси лабу по акустике с пятницы на вторник", "Она во вторник, 20.10."),
    ("в среду репетиция хора", "Да, репетиция хора в среду есть в плане."),
    ("репетиция хора 28.10", "Верно, 28.10 репетиция."),  # any day of the series
    # he asks for nothing: a thing told of, another person, a condition, a denial, how far it is
    ("спасибо, что перенёс лабу по акустике", "Пожалуйста, обращайся!"),
    ("не переноси лабу по акустике", "Хорошо, оставляю как есть."),
    ("сосед сдал лабу по акустике", "Рад за соседа!"),
    ("лаба по акустике почти готова", "Осталось чуть-чуть, удачи!"),
    ("лаба по акустике не готова", "До вторника успеешь."),
    ("репетиция хора прошла чудесно", "Здорово, поздравляю!"),
    ("если перенесут репетицию хора, буду рад", "Понимаю, отдых нужен."),
    ("скопировал лабу по акустике в другую папку, перенёс картинки", "Удобно, всё рядом."),
    ("лабу по акустике убрать нельзя", "Согласен, она важная."),
    ("весь вечер в субботу буду делать лабу по акустике", "Хватит сил, суббота свободна."),
    # words are asked for, not the plan
    ("придумай сообщение старосте", "Отправил лабу по акустике, проверь, пожалуйста."),
    ("расскажи шутку", "Заварил сторож чай и забыл про самовар."),
    ("переведи: в субботу купил лампочки", "I bought light bulbs on Saturday."),
    ("напиши отговорку для тренера", "Проспал, простите, дело было важное."),
    ("подскажи, как готовиться к зачёту", "Раздел за разделом, по часу в день."),
])
async def test_a_reply_that_is_true_or_promises_nothing_keeps_its_words(env, said, text):
    assert await told(env, said, text) == text


async def test_what_the_plan_has_may_be_said_to_be_there(env):
    assert await told(env, "надо купить лампочки", "В плане есть: купить лампочки.") == "В плане есть: купить лампочки."


async def test_talk_of_a_change_just_made_gets_no_line(env):
    item = next(i for i in await env.ctx.items.query() if i.title == "лаба по акустике")
    await env.ctx.journal.add("g1", "update", item.id, {"start_at": "2026-10-19"}, {"start_at": "2026-10-20"})
    assert await told(env, "отлично, лабу по акустике перенесли", "Да, времени стало больше.") == \
        "Да, времени стало больше."


async def test_a_new_request_right_after_a_change_is_not_passed_over(env):
    item = next(i for i in await env.ctx.items.query() if i.title == "лаба по акустике")
    await env.ctx.journal.add("g1", "update", item.id, {"start_at": "2026-10-19"}, {"start_at": "2026-10-20"})
    assert "не менял" in await told(env, "закрой лабу по акустике", "Отлично, минус одно дело!")


async def test_a_fact_to_keep_for_the_future_is_offered_with_a_button(env):
    sent = await told(env, "учти на будущее: созвоны удобнее днём", "Буду знать.")
    assert "запомнить: «созвоны удобнее днём»" in sent
