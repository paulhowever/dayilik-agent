"""Obsidian on the server: the pages sent to data/vault are indexed by mtime (FTS5), the assistant's own
call picks the vault tool, the second call answers only from the found pages under its own token sublimit, and
/status shows when the vault came and how many pages it has."""

import os
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.bot.handlers_core import status_answer
from planner.services import assistant, history
from planner.settings import validate_setting
from tests.fakes import CHAT, make_env

MSK = ZoneInfo("Europe/Moscow")
BOT = 90
NONE = {"action": "none", "action_arg": "", "tool": "none", "tool_query": "", "tool_topic": "", "tool_from": "",
        "tool_to": ""}
WATCHER = """---
aliases: [weather-log, Дневник погоды]
updated: 2026-10-30
---
# Weather Log

Бот записывает погоду за окном и пишет в Telegram,
когда она меняется.

## Как устроен
- Опрос датчика раз в минуту, без ML-моделей.
- Живёт на сервере, в Docker.
"""
GIGA = """---
updated: 2026-10-30
---
# LLM в dayilik — только GigaChat

Решение: бот зовёт только GigaChat, запасные модели 2-Max и 2-Pro.
"""


def page(root, rel, text, mtime=None):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    await e.ctx.topics.upsert(BOT, "бот")
    e.llm.responses["vault"] = lambda content: {"text": "Опрашивает датчик раз в минуту и живёт в Docker."}
    return e


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    page(root, "projects/Weather Log.md", WATCHER)
    page(root, "decisions/LLM в dayilik — только GigaChat.md", GIGA)
    return root


def tool(query):
    return lambda content: {**NONE, "text": "ищу в ваулте", "tool": "vault", "tool_query": query}


async def ask(env, question):
    await assistant.reply(env.ctx, question, chat_id=CHAT, thread_id=BOT, reply_to=1)
    return env.tg.sent[-1]


def tasks(env):
    return [task for task, _, _ in env.llm.calls]


# --- the index ------------------------------------------------------------------------------------------------

async def test_reindex_reads_the_pages_and_their_titles(env, vault):
    assert await env.ctx.vault.reindex() == (2, 0)
    assert await env.ctx.vault.titles() == ["LLM в dayilik — только GigaChat", "Weather Log"]
    assert await env.ctx.vault.count() == 2


async def test_reindex_touches_only_changed_pages_and_drops_removed_ones(env, vault):
    await env.ctx.vault.reindex()
    assert await env.ctx.vault.reindex() == (0, 0)
    page(vault, "projects/Weather Log.md", WATCHER.replace("раз в минуту", "раз в 30 секунд"), mtime=2_000_000_000)
    (vault / "decisions/LLM в dayilik — только GigaChat.md").unlink()
    assert await env.ctx.vault.reindex() == (1, 1)
    assert await env.ctx.vault.titles() == ["Weather Log"]
    found = await env.ctx.vault.find("секунд*")
    assert [p.title for p in found] == ["Weather Log"]


async def test_reindex_without_a_vault_is_empty(env):
    assert await env.ctx.vault.reindex() == (0, 0)
    assert await env.ctx.vault.titles() == []
    assert env.ctx.vault.synced_at() is None


async def test_only_markdown_pages_count_and_hidden_files_are_skipped(env, vault):
    page(vault, ".synced", "2026-10-16T11:00:00+03:00\n")
    page(vault, "projects/picture.png", "not a page")
    assert await env.ctx.vault.reindex() == (2, 0)


async def test_find_by_words_by_alias_and_by_exact_title(env, vault):
    await env.ctx.vault.reindex()
    assert [p.title for p in await env.ctx.vault.find("docker*")] == ["Weather Log"]
    assert [p.title for p in await env.ctx.vault.find("дневник погоды")] == ["Weather Log"]
    found = await env.ctx.vault.find("устро*", question="как у меня устроен weather log?")
    assert found[0].title == "Weather Log"
    assert await env.ctx.vault.find("квантов* физик*") == []


async def test_plain_words_find_inflected_forms(env, vault):
    page(vault, "projects/Робастная статистика (лабы).md",
         "# Робастная статистика (лабы)\n\nСдал в лабах по робастной статистике.\n")
    await env.ctx.vault.reindex()
    assert [p.title for p in await env.ctx.vault.find("лабах робастный")] == ["Робастная статистика (лабы)"]


async def test_short_names_count_only_as_the_whole_query(env, vault):
    page(vault, "tools/Go.md", "# Go\n\nЯзык.\n")
    await env.ctx.vault.reindex()
    found = await env.ctx.vault.find("docker*", question="go, как устроен деплой в docker?")
    assert [p.title for p in found] == ["Weather Log"]
    assert [p.title for p in await env.ctx.vault.find("go")] == ["Go"]


async def test_synced_at_without_the_mark_is_the_newest_page(env, vault):
    os.utime(vault / "projects/Weather Log.md", (1_792_130_400, 1_792_130_400))
    os.utime(vault / "decisions/LLM в dayilik — только GigaChat.md", (1_700_000_000, 1_700_000_000))
    assert env.ctx.vault.synced_at() == datetime.fromtimestamp(1_792_130_400, MSK)


async def test_a_found_page_brings_its_gist_and_the_lines_around_the_match(env, vault):
    await env.ctx.vault.reindex()
    [watcher] = await env.ctx.vault.find("docker*")
    assert watcher.updated == "2026-10-30"
    assert watcher.text.startswith("Бот записывает погоду")
    assert "в Docker" in watcher.text


async def test_found_pages_stay_within_the_budget(env, vault):
    long = "# Длинная\n\nСуть длинной страницы.\n\n" + "\n".join(f"- строка {n} про docker" for n in range(800))
    page(vault, "projects/Длинная.md", long)
    await env.ctx.vault.reindex()
    found = await env.ctx.vault.find("docker*")
    assert 1 <= len(found) <= 3
    assert sum(len(p.text) for p in found) <= 4000


async def test_a_query_fts_refuses_finds_nothing(env, vault):
    await env.ctx.vault.reindex()
    assert await env.ctx.vault.find('"*) OR (') == []


async def test_synced_at_is_the_time_the_mac_wrote(env, vault):
    page(vault, ".synced", "2026-10-16T11:05:00+03:00\n")
    assert env.ctx.vault.synced_at() == datetime(2026, 10, 16, 11, 5, tzinfo=MSK)
    page(vault, ".synced", "garbage")
    assert env.ctx.vault.synced_at() is not None  # falls back to the file's own mtime


async def test_the_vault_job_is_scheduled_every_ten_minutes():
    from planner.scheduler import CORE_JOBS

    job = next(j for j in CORE_JOBS if j.id == "core.vault")
    assert job.interval_seconds == 600 and job.after_start is not None


# --- the tool -------------------------------------------------------------------------------------------------

async def test_the_prompt_lists_the_vault_topics_only_when_there_are_pages(env, vault):
    prompt = await assistant.system_prompt(env.ctx)
    assert "vault" not in prompt
    await env.ctx.vault.reindex()
    prompt = await assistant.system_prompt(env.ctx)
    assert "vault" in prompt and "Weather Log" in prompt and "LLM в dayilik — только GigaChat" in prompt
    assert "Бот записывает погоду" not in prompt  # the texts never go into every call


async def test_a_vault_question_is_answered_from_the_found_pages(env, vault):
    await env.ctx.vault.reindex()
    env.llm.responses["assistant"] = tool("weather log")
    sent = await ask(env, "как у меня устроен weather log?")
    assert tasks(env) == ["assistant", "vault"]
    content = env.llm.requests[-1].content
    assert "Weather Log" in content and "без ML-моделей" in content and "2026-10-30" in content
    assert "Опрашивает датчик раз в минуту" in sent.text
    assert sent.text.endswith("<i>из ваулта: Weather Log</i>")


async def test_nothing_found_in_the_vault_says_so_without_a_second_call(env, vault):
    await env.ctx.vault.reindex()
    env.llm.responses["assistant"] = tool("квантов* физик*")
    sent = await ask(env, "что я писал про квантовую физику?")
    assert tasks(env) == ["assistant"]
    assert "В ваулте про это нет" in sent.text


async def test_the_vault_sublimit_leaves_the_gists(env, vault):
    await env.ctx.vault.reindex()
    await env.ctx.kv.set("vault_daily_tokens", 1000)
    await env.ctx.usage.add_tokens(env.clock.today(), "GigaChat-3-Ultra", 900, 100, task=history.VAULT_TASK)
    env.llm.responses["assistant"] = tool("weather log")
    sent = await ask(env, "как устроен weather log?")
    assert tasks(env) == ["assistant"]
    gist = "Бот записывает погоду за окном и пишет в Telegram, когда она меняется."
    assert f"<b>Weather Log</b>: {gist}" in sent.text
    assert "лимит вопросов к ваулту" in sent.text


async def test_without_the_model_the_answer_is_the_gists(env, vault):
    from planner.llm.base import LLMError

    await env.ctx.vault.reindex()
    env.llm.responses["assistant"] = tool("weather log")

    def down(content):
        raise LLMError("boom")

    env.llm.responses["vault"] = down
    sent = await ask(env, "как устроен weather log?")
    assert "<b>Weather Log</b>" in sent.text and "из ваулта" in sent.text


def test_a_vault_tool_needs_words():
    assert history.from_answer({"tool": "vault", "tool_query": ""}, ["itmo"]) is None
    q = history.from_answer({"tool": "vault", "tool_query": "price", "tool_topic": "itmo",
                             "tool_from": "2026-10-01"}, ["itmo"])
    assert q == history.Query("vault", "price", None, None, None)


def test_vault_daily_tokens_has_its_own_rule():
    assert validate_setting("vault_daily_tokens", "60000") == 60000
    with pytest.raises(ValueError):
        validate_setting("vault_daily_tokens", "много")
    with pytest.raises(ValueError):
        validate_setting("vault_daily_tokens", "-1")


# --- /status --------------------------------------------------------------------------------------------------

async def test_status_before_the_first_sync(env):
    assert "Ваулт: ещё не приходил" in await status_answer(env.ctx)


async def test_status_shows_when_the_vault_came_and_how_many_pages(env, vault):
    page(vault, ".synced", "2026-10-16T11:05:00+03:00\n")
    await env.ctx.vault.reindex()
    assert "Ваулт: 2 страницы, пришёл 16.10 11:05" in await status_answer(env.ctx)


async def test_status_warns_when_the_vault_is_stale(env, vault):
    page(vault, ".synced", "2026-10-13T09:00:00+03:00\n")
    await env.ctx.vault.reindex()
    assert "⚠️ Ваулт: 2 страницы, пришёл 13.10 09:00" in await status_answer(env.ctx)
