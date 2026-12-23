"""The owner's «Не то» and /undo of a capture keep the pair «his message →
what the bot recorded» in data/users/<id>/parse_misses.jsonl (his data on his server, never a log, never the model);
scripts/eval_misses replays the file through the parser and says «верно N из M»."""

import json
import logging

import pytest

from planner.models import ItemStatus
from planner.services import capture, parse_misses
from scripts.eval_misses import replay, verdict
from tests.fakes import CHAT, ScriptedLLM, live_env
from tests.test_access import UID, Welcome, let_in, make_access, started, stopped
from tests.test_access import say as say_as
from tests.test_capture import env, news, press, send  # noqa: F401  (env: the fixture)

TEXT = "дз до 24.11 и хлеб в пятницу"


@pytest.fixture
async def guest_env(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path)))
    await make_access(e, tmp_path, features=[Welcome()])
    yield e
    await stopped(e)


def misses(ctx) -> list[dict]:
    path = ctx.path(parse_misses.FILE)
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


async def test_not_that_keeps_the_message_and_what_was_recorded(env, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG, logger="planner")
    env.llm.responses["assistant"] = news(topic="summary", lines="дз вычгем до 24.11\nкупить хлеб")
    await send(env, TEXT, msg_id=220)
    recorded = await env.ctx.items.by_source(CHAT, 220)
    assert {i.title for i in recorded} == {"дз вычгем", "купить хлеб"}
    assert {i.status for i in recorded} == {ItemStatus.ACTIVE}  # in the plan before «Не то»
    assert await press(env, env.tg.sent[-1]) == "Убрал"
    gone = await env.ctx.items.by_source(CHAT, 220)
    assert {i.id for i in gone} == {i.id for i in recorded}  # the same two items, none left in the plan
    assert {i.status for i in gone} == {ItemStatus.DROPPED}
    (miss,) = misses(env.ctx)
    assert miss["text"] == TEXT and miss["via"] == "wrong" and miss["topic"] == "summary"
    assert miss["lines"] == "дз вычгем до 24.11\nкупить хлеб"
    assert miss["date"] == "2026-10-16T12:00"  # his message's local time: the replay counts days from it
    got = {(g["title"], g["type"], g["date"]) for g in miss["got"]}
    assert ("дз вычгем", "deadline", "2026-11-24") in got and len(miss["got"]) == 2
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("planner")]
    assert all(TEXT not in m and "хлеб" not in m for m in ours)


async def test_undo_of_a_capture_keeps_it_too(env):  # noqa: F811
    env.llm.responses["assistant"] = news(topic="summary", lines="дз вычгем до 24.11")
    await send(env, TEXT, msg_id=221)
    await send(env, "/undo", msg_id=222)
    assert {i.status for i in await env.ctx.items.by_source(CHAT, 221)} == {ItemStatus.DROPPED}
    (miss,) = misses(env.ctx)
    assert miss["via"] == "undo" and miss["text"] == TEXT and miss["got"][0]["title"] == "дз вычгем"


async def test_undo_of_something_else_keeps_nothing(env):  # noqa: F811
    await send(env, "/undo", msg_id=223)
    assert misses(env.ctx) == []


async def test_a_guest_s_not_that_is_never_kept(guest_env):
    t = await let_in(guest_env)
    t.llm.responses["assistant"] = news(topic="summary", lines="сдать лабу до 20.10")
    await say_as(guest_env, UID, "надо сдать лабу до 20.10")
    row = await capture.capture_row(t, 1)
    assert await capture.press(t, 1, "undo", chat_id=UID, msg_id=row["bot_msg_id"], html="") == "Убрал"
    assert [i.status for i in await t.items.query(statuses=[ItemStatus.DROPPED])]  # it was undone…
    assert misses(t) == [] and misses(guest_env.ctx) == []  # …and kept nowhere


# --- the replay ----------------------------------------------------------------------------------------------

GOT = [{"title": "дз вычгем", "type": "task", "date": None, "time": None}]


def test_without_expect_right_means_not_the_same_mistake_again():
    assert not verdict({"got": GOT}, [dict(GOT[0])])
    assert verdict({"got": GOT}, [{**GOT[0], "type": "deadline", "date": "2026-11-24"}])


def test_with_expect_the_eval_parse_score_decides():
    sample = {"got": GOT, "expect": [{"title": "дз вычгем", "type": "deadline", "date": "2026-11-24"}]}
    assert verdict(sample, [{**GOT[0], "type": "deadline", "date": "2026-11-24"}])
    assert not verdict(sample, [{**GOT[0], "type": "deadline", "date": "2026-11-25"}])


@pytest.fixture
async def glossary(db):
    from planner.repo import GlossaryRepo

    return GlossaryRepo(db)


async def test_replay_counts_right_of_all(db, clock, glossary):
    llm = ScriptedLLM(db, clock, {"хлеб": {"type": "task", "title": "купить хлеб", "date": None}})
    samples = [
        {"text": "купить хлеб", "date": "2026-10-16T12:00", "topic": "summary", "got": GOT},  # differs: right
        {"text": "дз вычгем", "date": "2026-10-16T12:00", "topic": "summary",
         "got": [{"title": "дз вычгем", "type": "task", "date": None, "time": None}]},  # the same again: wrong
    ]
    right, total, lines = await replay(samples, llm, glossary, "Europe/Moscow")
    assert (right, total) == (1, 2) and lines[-1] == "верно 1 из 2"
