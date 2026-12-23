"""Importance: a word in the line sets the level by code, before the
model and without it, and leaves the title; a groupmate's line never gets one; a pinned «срочно:» section is high."""

from __future__ import annotations

import pytest

from planner.llm.base import ProviderUnavailable
from planner.services.parse import PARSE_SCHEMA
from planner.services.pinned import sync_pinned
from planner.text import importance
from tests.fakes import make_env, make_msg
from tests.test_pinned import pinned


@pytest.mark.parametrize("text, level, rest", [
    ("важно: отчёт до пт", "high", "отчёт до пт"),
    ("отчёт до пт, срочно", "high", "отчёт до пт"),
    ("обязательно позвонить маме", "high", "позвонить маме"),
    ("! отчёт до пт", "high", "отчёт до пт"),
    ("отчёт до пт!!", "high", "отчёт до пт"),
    ("ДЗ 3 до 5.12, это важно!!", "high", "ДЗ 3 до 5.12"),
    ("важно не забыть паспорт", "high", "не забыть паспорт"),
    ("критично: сдать справку", "high", "сдать справку"),
    ("🔥 сдать справку", "high", "сдать справку"),
    ("сдать справку ‼️", "high", "сдать справку"),
    ("купить молоко!", None, "купить молоко!"),
    ("купить молоко", None, "купить молоко"),
    ("не важно, когда", "low", ""),
    ("постирать куртку, не важно, когда", "low", "постирать куртку"),
    ("разобрать загрузки, не горит", "low", "разобрать загрузки"),
    ("не срочно: почитать про докер", "low", "почитать про докер"),
    ("неважно когда — постирать куртку", "low", "постирать куртку"),
    ("сходить в музей, если успею", "low", "сходить в музей"),
    ("не обязательно: зайти в библиотеку", "low", "зайти в библиотеку"),
    ("когда-нибудь: выучить испанский", "low", "выучить испанский"),
    ("по возможности: разобрать почту", "low", "разобрать почту"),
    ("несрочный звонок", None, "несрочный звонок"),
    # inside a sentence the word is his speech, not a level: neither the level nor the title changes
    ("узнать, что важно для собеса", None, "узнать, что важно для собеса"),
    ("написать Коле, что отчёт не срочно", None, "написать Коле, что отчёт не срочно"),
    ("спросить, обязательно ли приходить на пару", None, "спросить, обязательно ли приходить на пару"),
    ("обязательно ли приходить на пару", None, "обязательно ли приходить на пару"),
    ("выяснить, насколько срочно нужен отчёт", None, "выяснить, насколько срочно нужен отчёт"),
    # a quote or a link keeps its words
    ("прочитать статью «Почему важно спать»", None, "прочитать статью «Почему важно спать»"),
    ('прочитать статью "Это срочно"', None, 'прочитать статью "Это срочно"'),
    ("глянуть https://ex.com/a!!", None, "глянуть https://ex.com/a!!"),
])
def test_a_word_sets_the_level_and_leaves_the_title(text, level, rest):
    assert importance.split(text) == (level, rest)


@pytest.mark.parametrize("text", ["экзамен по стате 12.12", "зачёт по физре в пн", "защита лабы 3 в чт",
                                  "кр по матану 5.12", "собеседование в чт 14:00", "собес в чт",
                                  "защитить лабу 2 до пт", "завтра экзамен по стате", "написать кр по матану"])
def test_an_exam_is_high_by_its_kind(text):
    assert importance.of_kind(text) == "high"


@pytest.mark.parametrize("text", ["купить батарейки", "зачетка в деканат", "лаба 2 по защите информации до пт",
                                  "купить подарок Коле к защите диплома", "помочь Лиде с кр",
                                  "узнать, что важно для собеса"])
def test_other_deeds_have_no_kind(text):
    assert importance.of_kind(text) is None


@pytest.mark.parametrize("reply, level", [("важно", "high"), ("!", "high"), ("Срочно.", "high"),
                                          ("не горит", "low"), ("неважно", "low"), ("обычное", ""),
                                          ("в itmo", None), ("важно, но завтра", None)])
def test_a_reply_names_a_level_only_as_the_whole_reply(reply, level):
    assert importance.answer(reply) == level


def test_the_model_may_say_the_level_and_gigachat_reads_it():
    from planner.llm.schema import adapt_schema

    field = PARSE_SCHEMA["properties"]["items"]["items"]["properties"]["importance"]
    assert {"type": "null"} in field["anyOf"]
    adapted, nullable = adapt_schema(PARSE_SCHEMA)
    assert adapted["properties"]["items"]["items"]["properties"]["importance"]["enum"] == ["high", "low", ""]
    assert ("items", "*", "importance") in nullable


@pytest.fixture
async def env(db, clock):
    return await make_env(db, clock)


async def _one(env, text, *, quiet=False, topic="summary", msg_id=500):
    rec = await env.ctx.intake.capture(make_msg(text, msg_id=msg_id, topic=topic, thread_id=None), quiet=quiet)
    (item,) = rec.created
    return item


async def test_the_word_is_read_by_code_and_cut_from_the_title(env):
    env.llm.rules = {"отчёт": {"type": "deadline", "title": "важно: отчёт", "date": "2026-10-23"}}
    item = await _one(env, "важно: отчёт до пт")
    assert item.meta.get("importance") == "high" and item.title == "отчёт"


async def test_one_exclamation_is_no_level_and_low_is_low(env):
    item = await _one(env, "купить молоко!")
    assert "importance" not in item.meta and item.title == "купить молоко!"
    item = await _one(env, "постирать куртку, не важно, когда", msg_id=501)  # the model gives the line back as is
    assert item.meta.get("importance") == "low" and item.title == "постирать куртку"


async def test_without_the_model_the_line_keeps_its_name(env):
    env.llm.fail = ProviderUnavailable("503")
    item = await _one(env, "постирать куртку, не важно, когда")
    assert item.meta.get("importance") == "low" and item.title == "постирать куртку"


@pytest.mark.parametrize("line", ["узнать, что важно для собеса", "прочитать статью «Почему важно спать»"])
async def test_a_word_inside_a_sentence_changes_nothing(env, line):
    item = await _one(env, line)
    assert "importance" not in item.meta and item.title == line


async def test_a_subject_named_defence_is_no_level(env):
    env.llm.rules = {"лаба 2": {"type": "deadline", "title": "лаба 2", "date": "2026-10-23",
                                "subject": "Защита информации"}}
    item = await _one(env, "лаба 2 по защите информации до пт", topic="itmo")
    assert "importance" not in item.meta


async def test_the_model_off_gives_the_same_level(env):
    env.llm.fail = ProviderUnavailable("503")
    item = await _one(env, "важно: отчёт до пт")
    assert item.meta.get("fallback") and item.meta.get("importance") == "high"
    assert item.title == "отчёт до пт"


async def test_the_models_level_counts_only_when_the_code_found_none(env):
    env.llm.rules = {"доклад": {"title": "доклад", "importance": "high"},
                     "молоко": {"title": "купить молоко", "importance": "high"}}
    assert (await _one(env, "доклад")).meta.get("importance") == "high"
    assert (await _one(env, "купить молоко, не горит", msg_id=501)).meta.get("importance") == "low"


async def test_an_exam_is_high_without_a_word(env):
    env.llm.rules = {"экзамен": {"type": "event", "title": "экзамен по стате", "date": "2026-12-12"}}
    item = await _one(env, "экзамен по стате 12.12", topic="itmo")
    assert item.meta.get("importance") == "high" and item.title == "экзамен по стате"


async def test_a_groupmates_line_gets_no_level_and_keeps_no_word(env):
    env.llm.rules = {"ДЗ 3": {"type": "deadline", "title": "ДЗ 3, это важно!!", "date": "2026-12-05"}}
    item = await _one(env, "ДЗ 3 до 5.12, это важно!!", quiet=True, topic="itmo")
    assert "importance" not in item.meta and item.title == "ДЗ 3"


@pytest.mark.nonprod(plan_source="pin")
async def test_a_pinned_urgent_section_is_high(env):
    await env.ctx.kv.set("plan_source", "pin")
    env.tg.pinned_message = pinned("срочно:\nотчёт до пт\nкупить молоко\n\nпостирать куртку")
    assert await sync_pinned(env.ctx) is True
    levels = {i.title: i.meta.get("importance") for i in await env.ctx.items.open_items()}
    assert levels == {"отчёт до пт": "high", "купить молоко": "high", "постирать куртку": None}
