"""`dayilik chat`: the bot in a terminal through the production dispatcher, offline on recorded answers by default."""

from __future__ import annotations

import json

import pytest

from planner import cli
from planner.config import Settings
from planner.llm.recorded import RecordedProvider, load
from planner.services.assistant import CAPTURE_SCHEMA
from planner.services.parse import PARSE_SCHEMA

ADD, MOVE = "сдать отчёт по практике до пятницы", "отчёт перенесли на понедельник"


async def talk(tmp_path, *lines: str) -> list[str]:
    """What the terminal shows after each line, as one text per line."""
    shown: list[str] = []
    answers: list[str] = []
    left = iter(lines)

    async def read() -> str | None:
        answers.append("\n".join(shown))
        shown.clear()
        return next(left, None)

    await cli.chat(cli.demo_settings(tmp_path), read, shown.append, recorded=True)
    assert len(answers) == len(lines) + 1  # the greeting, then an answer to every line
    return answers


async def test_a_task_is_added_moved_and_the_move_is_undone(tmp_path):
    hello, added, asked, moved, undone, plan = await talk(tmp_path, ADD, MOVE, "1", "/undo", "/week")
    assert "придуманы заранее" in hello and ADD in hello
    assert "📌" in added and "сдать отчёт по практике" in added and "16" in added
    assert "Перенести?" in asked and "[1] ✅ Да" in asked and "[2] ✖ Нет" in asked
    assert "перенёс: на пн, 19 окт" in moved
    assert "Откатил" in undone
    assert "16 окт" in plan and "19 окт" not in plan and "сдать отчёт по практике" in plan


async def test_a_message_without_a_recorded_answer_is_told_so_and_nothing_is_recorded(tmp_path):
    _, answer = await talk(tmp_path, "купить слона")
    assert "Это демо" in answer and "📌" not in answer


async def test_the_talk_ends_at_quit(tmp_path):
    read = iter(["/quit", ADD])
    shown: list[str] = []

    async def line() -> str | None:
        return next(read, None)

    await cli.chat(cli.demo_settings(tmp_path), line, shown.append, recorded=True)
    assert next(read) == ADD and "📌" not in "\n".join(shown)


async def test_a_broken_recording_and_an_unknown_task_fail_as_an_outage_does():
    from planner.llm.base import LLMRequest, ProviderUnavailable

    with pytest.raises(ProviderUnavailable):
        await RecordedProvider().complete(LLMRequest("weekly_review", "", "{}", {}))


def test_every_recorded_answer_fits_the_schema_the_code_asks_for():
    scenes = load()
    assert scenes
    for scene in scenes:
        assert set(scene["assistant"]) <= set(CAPTURE_SCHEMA["properties"]), scene["said"]
        for line in scene.get("parse", []):
            assert set(line) <= set(PARSE_SCHEMA["properties"]["items"]["items"]["properties"]), scene["said"]
    json.dumps(scenes)


def test_a_key_means_the_real_model_and_offline_wins_over_it(tmp_path):
    with_key = Settings(_env_file=None, anthropic_api_key="test-key")
    assert cli.wants_recorded(Settings(_env_file=None, anthropic_api_key=None, gigachat_auth_key=None), offline=False)
    assert not cli.wants_recorded(with_key, offline=False) and cli.wants_recorded(with_key, offline=True)


def test_the_real_settings_keep_the_key_and_leave_the_bot_out(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=test-key\nBOT_TOKEN=x\nPLANNER_CHAT_ID=-5\nOWNER_ID=9\n")
    settings = cli.live_settings()
    assert settings.anthropic_api_key == "test-key" and settings.bot_token == ""
    assert (settings.owner_id, settings.planner_chat_id) == (cli.YOU, None)
    assert settings.data_dir == "data/chat"  # never the bot's own base


SERVER = {"openai_base_url": "http://localhost:11434/v1", "openai_model": "qwen2.5:3b"}


def test_a_server_of_ones_own_is_a_real_model_too():
    keyless = {"anthropic_api_key": None, "gigachat_auth_key": None}
    assert not cli.wants_recorded(Settings(_env_file=None, **keyless, **SERVER), offline=False)
    assert cli.wants_recorded(Settings(_env_file=None, **keyless, openai_base_url=SERVER["openai_base_url"],
                                       openai_model=None), offline=False)


def test_live_without_a_model_says_what_to_set_and_stops(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for name in ("ANTHROPIC_API_KEY", "GIGACHAT_AUTH_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["chat", "--live"])
    assert stopped.value.code == 2 and "OPENAI_BASE_URL" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["chat", "--live", "--offline"])


async def test_the_greeting_speaks_of_money_only_when_a_call_may_cost_some(tmp_path, monkeypatch):
    async def end():
        return None

    local, remote = SERVER["openai_base_url"], "https://models.example.com/v1"
    cases = [("openai", local, False), ("openai", remote, True), ("openai,anthropic", local, True),
             ("anthropic", local, True)]
    for n, (order, url, paid) in enumerate(cases):
        settings = cli.demo_settings(tmp_path / str(n)).model_copy(update={
            **SERVER, "openai_base_url": url, "anthropic_api_key": "test-key", "llm_order": order})
        shown: list[str] = []
        await cli.chat(settings, end, shown.append, recorded=False)
        assert ("платные" in shown[0]) is paid, (order, url)
        assert ("qwen2.5:3b" in shown[0]) is not paid, (order, url)
