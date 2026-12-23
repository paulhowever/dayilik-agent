"""A forward to the chat with the bot: the dialog memory marks it, so nobody's words are taken for his own.
Only the memory: the model's question and the capture get the text as it is."""

from dataclasses import replace

import pytest

from planner.services import tickets
from planner.services.chat import FORWARDED, OWN_WORDS, chat_text
from tests.fakes import BOT_THREAD, CHAT, make_env, make_msg
from tests.test_capture import NONE

TEXT = "дз вычгем до 24.11"


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    await e.ctx.topics.upsert(BOT_THREAD, "бот")
    e.llm.rules = {"дз вычгем": {"type": "deadline", "title": "дз вычгем", "date": "2026-11-24"}}
    e.llm.responses["assistant"] = lambda content: {**NONE, "text": "ок"}
    return e


def msg(text=TEXT, n=1, *, forwarded=False, **kw):
    return make_msg(text, n, thread_id=BOT_THREAD, topic="bot", forward_from="Женя Иванов" if forwarded else None,
                    kind="forward" if forwarded else "text", **kw)


async def his_turns(env):
    return [t for role, t in await env.ctx.turns.recent(CHAT, BOT_THREAD, env.clock.now().replace(hour=0), 50)
            if role == "user"]


def questions(env):
    return [r.content for r in env.llm.requests if r.task == "assistant"]


async def test_a_forward_is_marked_without_its_sender_s_name(env):
    await chat_text(env.ctx, msg(forwarded=True))
    assert await his_turns(env) == [FORWARDED + TEXT] and FORWARDED == "Переслано: "


async def test_his_own_message_is_kept_as_it_was(env):
    await chat_text(env.ctx, msg())
    assert await his_turns(env) == [TEXT]


async def test_the_model_gets_the_same_question_and_quote(env):
    await chat_text(env.ctx, msg(), quoted="цитата ответа")
    await env.ctx.db.execute("DELETE FROM assistant_turns")
    await chat_text(env.ctx, msg(n=2, forwarded=True), quoted="цитата ответа")
    own, forwarded = questions(env)
    assert own == forwarded and "цитата ответа" in own


async def test_a_forwarded_voice_and_table_are_marked_too(env):
    await chat_text(env.ctx, replace(msg("я не ем мясо", forwarded=True), kind="voice", transcript="я не ем мясо"))
    await chat_text(env.ctx, msg("a | b", 2, forwarded=True), said="прислал файл x.xlsx")
    assert await his_turns(env) == [FORWARDED + "я не ем мясо", FORWARDED + "прислал файл x.xlsx"]


async def test_the_capture_records_the_text_as_it_is(env):
    env.llm.responses["assistant"] = lambda content: {**NONE, "capture": "yes", "capture_topic": "itmo",
                                                      "capture_lines": TEXT}
    await chat_text(env.ctx, msg(forwarded=True))
    [row] = await env.ctx.db.fetchall("SELECT text, lines FROM captures")
    assert row["text"] == TEXT and row["lines"] == TEXT
    [item] = await env.ctx.items.open_items()
    assert item.title == "дз вычгем"


async def test_remember_me_asked_by_a_forward_proposes_its_words(env):
    await chat_text(env.ctx, msg("запомни: зал теперь вт и чт", forwarded=True))
    [row] = await env.ctx.db.fetchall("SELECT kind, arg FROM chat_actions")
    assert row["kind"] == "remember" and "Переслано" not in row["arg"]


async def test_the_next_question_s_history_and_a_ticket_show_the_mark(env):
    await chat_text(env.ctx, msg(forwarded=True))
    await chat_text(env.ctx, msg("и что это?", 2))
    assert f"Собеседник: {FORWARDED}{TEXT}" in questions(env)[-1]
    assert any(line.endswith(f"он: {FORWARDED}{TEXT}") for line in await tickets._turns(env.ctx, env.clock.now()))


async def test_a_mark_that_cannot_be_kept_does_not_lose_the_answer(env):
    async def broken(ctx, m):
        raise RuntimeError("database is locked")
    env.ctx.extras[OWN_WORDS] = broken
    await chat_text(env.ctx, msg("как дела"))
    assert env.tg.sent[-1].text == "ок" and await his_turns(env) == ["как дела"]
