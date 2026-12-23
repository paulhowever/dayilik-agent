"""The format guard: whatever path a model's answer
takes to a person, a list it wrote in one line through «;» reaches them as lines."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from planner.features.proactive import weekly
from planner.models import Item, ItemStatus, ItemType
from planner.services import assistant
from planner.text.answer import run_on
from tests.fakes import CHAT, make_env

MSK = ZoneInfo("Europe/Moscow")
BOT = 90
RUN_ON = "На неделе лабы: 3 нояб — базы данных (17:00–20:00); 13 нояб — лаба по химии 2; 24 нояб — ряды."
NONE = {"action": "none", "action_arg": "", "tool": "none", "tool_query": "", "tool_topic": "", "tool_from": "",
        "tool_to": ""}
PAGE = "---\nupdated: 2026-10-30\n---\n# Weather Log\n\nБот записывает погоду за окном.\n"


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    await e.ctx.topics.upsert(BOT, "бот")
    return e


def tool(name, query, topic=""):
    return lambda content: {**NONE, "text": "ищу", "tool": name, "tool_query": query, "tool_topic": topic}


async def _reply(env, question):
    await assistant.reply(env.ctx, question, chat_id=CHAT, thread_id=BOT, reply_to=1)
    return env.tg.sent[-1].text


async def via_assistant(env, tmp_path):
    env.llm.responses["assistant"] = lambda content: {**NONE, "text": RUN_ON}
    return await _reply(env, "какие лабы на неделе?")


async def via_history(env, tmp_path):
    await env.ctx.items.insert(Item(type=ItemType.TASK, title="лаба 3 стата", topic="itmo", status=ItemStatus.DONE,
                                    start_at=datetime.combine(date(2026, 10, 14), time(), tzinfo=MSK), all_day=True))
    env.llm.responses["assistant"] = tool("last", "лаб* стат*", "itmo")
    env.llm.responses["history_answer"] = lambda content: {"text": RUN_ON}
    return await _reply(env, "когда я сдавал лабы по стате?")


async def via_vault(env, tmp_path):
    page = tmp_path / "vault" / "projects" / "Weather Log.md"
    page.parent.mkdir(parents=True)
    page.write_text(PAGE, encoding="utf-8")
    await env.ctx.vault.reindex()
    env.llm.responses["assistant"] = tool("vault", "weather log")
    env.llm.responses["vault"] = lambda content: {"text": RUN_ON}
    return await _reply(env, "как устроен weather log?")


async def via_weekly(env, tmp_path):
    env.llm.responses["weekly_review"] = lambda content: {"text": RUN_ON}
    stats = weekly.WeekStats(date(2026, 10, 12), done=[Item(type=ItemType.TASK, title="лаба 2", topic="itmo")])
    comment = await weekly.week_comment(env.ctx, stats)
    return weekly.summary_text(stats, comment, weekly.WeekDraft(date(2026, 10, 19), "", []))


@pytest.mark.parametrize("path", [via_assistant, via_history, via_vault, via_weekly],
                         ids=lambda f: f.__name__.removeprefix("via_"))
async def test_a_run_on_list_reaches_a_person_as_lines(env, tmp_path, path):
    text = await path(env, tmp_path)
    assert "3 нояб — базы данных" in text, text
    assert not run_on(text), text
