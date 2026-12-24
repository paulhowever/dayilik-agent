"""A line the chat model gave to record and the parse skipped is named, not lost."""

from __future__ import annotations

import pytest

from planner.models import Item, ItemStatus, ItemType
from planner.services import assistant
from tests.fakes import CHAT, make_env, make_msg
from tests.test_capture import NONE


@pytest.fixture
async def env(db, clock, tmp_path):
    return await make_env(db, clock, data_dir=str(tmp_path))


async def record(env, said: str, lines: str, read: list[str], skipped: list[int]) -> list[str]:
    env.llm.responses["assistant"] = lambda content: {**NONE, "capture": "yes", "capture_topic": "summary",
                                                      "capture_lines": lines}
    env.llm.responses["parse"] = lambda content: {
        "items": [{"segment": n, "type": "task", "title": t, "confidence": 0.9} for n, t in enumerate(read) if t],
        "skipped": skipped}
    msg = make_msg(said, 501, topic="bot", thread_id=90)
    await assistant.reply(env.ctx, said, chat_id=CHAT, thread_id=90, reply_to=501, msg=msg)
    return env.tg.sent[0].text.splitlines()


async def test_a_skipped_line_of_several_is_named(env):
    shown = await record(env, "купить гуашь и сварить варенье", "купить гуашь\nсварить варенье", ["купить гуашь"], [1])
    assert shown[0].startswith("📌 купить гуашь") and shown[-1] == "Не записал: «сварить варенье». Пришли отдельно."


async def test_with_nothing_recorded_the_usual_words_are_said_once(env):
    shown = await record(env, "сварить варенье", "сварить варенье", [], [0])
    assert shown == [assistant.NOTHING_RECORDED]


async def test_a_line_that_became_an_item_is_not_named_as_skipped(env):
    shown = await record(env, "купить гуашь", "купить гуашь", ["купить гуашь"], [0])
    assert not any("Не записал" in x for x in shown)


async def test_beside_an_answer_the_skipped_line_is_named_too(env):
    env.llm.responses["assistant"] = lambda content: {**NONE, "text": "Варенье варят час.", "capture": "yes",
                                                      "capture_topic": "summary", "capture_lines": "сварить варенье"}
    env.llm.responses["parse"] = lambda content: {"items": [], "skipped": [0]}
    said = "сколько варить варенье? и запиши сварить варенье"
    await assistant.reply(env.ctx, said, chat_id=CHAT, thread_id=90, reply_to=501,
                          msg=make_msg(said, 501, topic="bot", thread_id=90))
    assert [m.text for m in env.tg.sent] == ["Варенье варят час.", "Не записал: «сварить варенье». Пришли отдельно."]


async def test_beside_a_question_to_close_the_skipped_line_is_named(env):
    await env.ctx.items.insert(Item(type=ItemType.TASK, title="лаба по акустике", topic="itmo",
                                    status=ItemStatus.ACTIVE))
    env.llm.responses["assistant"] = lambda content: {
        **NONE, "action": "done", "action_arg": "лаба по акустике", "capture": "yes", "capture_topic": "itmo",
        "capture_lines": "отчёт по акустике"}
    env.llm.responses["parse"] = lambda content: {"items": [], "skipped": [0]}
    said = "сдал лабу по акустике, запиши отчёт по акустике"
    await assistant.reply(env.ctx, said, chat_id=CHAT, thread_id=90, reply_to=501,
                          msg=make_msg(said, 501, topic="bot", thread_id=90))
    assert env.tg.sent[-1].text == "Не записал: «отчёт по акустике». Пришли отдельно."


async def test_many_skipped_lines_are_counted_not_listed(env):
    lines = ["купить гуашь", *(f"строка {n} " + "я" * 200 for n in range(8))]
    shown = await record(env, "\n".join(lines), "\n".join(lines), ["купить гуашь"], list(range(1, 9)))
    assert shown[-1].endswith(" и ещё 5. Пришли отдельно.") and len(shown[-1]) < 260


async def test_the_next_turn_knows_what_was_not_recorded(env):
    await record(env, "купить гуашь и сварить варенье", "купить гуашь\nсварить варенье", ["купить гуашь"], [1])
    turns = await assistant._history(env.ctx, CHAT, 90)
    assert "Не записал: «сварить варенье»" in turns[-1][1]


@pytest.mark.parametrize("line", ["список на праздник", "Покупки:", "дела по дому", "физика", "Матан", "спасибо!",
                                  "завтра", "запиши в план", "план на неделю", "Дела на завтра", "планы на среду",
                                  "на выходные", "к празднику", "для бабушки"])
async def test_a_line_that_names_no_deed_is_not_told_as_lost(env, line):
    shown = await record(env, f"{line}\nкупить гуашь", f"{line}\nкупить гуашь", ["", "купить гуашь"], [0])
    assert not any("Не записал" in x for x in shown)


@pytest.mark.parametrize("line", ["составить список гостей", "отчёт по физике", "гуашь и кисти", "план эссе", "к врачу",
                                  "на стрижку", "дела в деканате завтра", "для бабушки испечь"])
async def test_a_deed_that_looks_like_a_heading_is_told(env, line):
    shown = await record(env, f"{line}\nкупить кисти", f"{line}\nкупить кисти", ["", "купить кисти"], [0])
    assert shown[-1] == f"Не записал: «{line}». Пришли отдельно."


async def test_a_heading_with_nothing_under_it_is_told(env):
    said = "купить гуашь\nдля бабушки"
    assert (await record(env, said, said, ["купить гуашь"], [1]))[-1] == "Не записал: «для бабушки». Пришли отдельно."
