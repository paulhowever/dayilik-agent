"""`dayilik eval --live`: the same tasks and outcomes with a model's own answers; a fake provider is the model here."""

from __future__ import annotations

import json
from typing import Any

import pytest

pytest.importorskip("evals", reason="the image's test stage has no evals/")

from evals import command, live
from evals.faults import faulted
from evals.oracle import SILENT
from evals.play import Scripted
from evals.tasks import TASKS
from planner import cli
from planner.llm import LLM, ProviderUnavailable
from planner.repo.small import UsageRepo
from planner.services import assistant

BY_ID = {t.id: t for t in TASKS}


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(assistant, "RETRY_PAUSE", 0)  # the real wait before a second try


def llm_of(provider: Any) -> live.MakeLLM:
    return lambda db, clock: LLM(providers={"fake": provider}, usage=UsageRepo(db), clock=clock,
                                 paid_daily_limit=100, paid_order=["fake"])


class Down:
    name, paid = "fake", True

    async def complete(self, req: Any) -> dict[str, Any]:
        raise ProviderUnavailable("down")


async def test_the_model_answers_once_and_its_answer_is_played_without_the_guards_too():
    task = BY_ID["move-1"]
    model = Scripted(faulted(task)["says_done"])
    row = await live.one(task, llm_of(model))
    assert (row.on.outcome, row.off.outcome) == ("asked", SILENT)
    assert row.seen  # what he read: a reader of the file can judge for himself
    assert model.calls == ["assistant"] and row.calls == 1 and row.failed == 0


async def test_a_call_that_failed_is_counted_and_fails_the_same_way_without_the_guards():
    row = await live.one(BY_ID["move-1"], llm_of(Down()))
    assert row.failed == row.calls >= 1
    assert row.on == row.off


def test_the_first_tasks_are_of_every_family_and_none_is_left_out():
    order = live.in_turn(TASKS)
    families = {t.family for t in TASKS}
    assert {t.family for t in order[:len(families)]} == families
    assert sorted(t.id for t in order) == sorted(BY_ID)


async def test_the_limit_stops_before_the_next_task_and_the_file_says_how_many_were_run():
    ticks = iter(range(0, 10_000, 40))  # seconds: every look at the clock is 40 s later
    rows = await live.run(llm_of(Down()), TASKS, minutes=2, now=lambda: next(ticks), say=lambda _: None)
    assert 0 < len(rows) < 5
    made = live.results(rows, model="some-model", note="v1", date="2026-01-01", command="dayilik eval --live")
    assert made["tasks"] == [len(rows), len(TASKS)]
    assert (made["model"], made["note"], made["date"]) == ("some-model", "v1", "2026-01-01")
    assert json.loads(live.dumps(made)) == made
    assert "some-model" in live.table(made) and f"{len(rows)} of {len(TASKS)}" in live.table(made)


def test_live_without_a_model_stops(capsys, monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "GIGACHAT_AUTH_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # no .env here
    with pytest.raises(SystemExit) as stopped:
        cli.main(["eval", "--live"])
    assert stopped.value.code == 2 and "OPENAI_BASE_URL" in capsys.readouterr().err


def test_the_live_file_is_not_the_file_of_the_offline_run(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(command, "live_model", lambda parser: (llm_of(Down()), "some-model"))
    out = tmp_path / "live.json"
    cli.main(["eval", "--live", "--minutes", "0.0001", "--out", str(out)])
    assert json.loads(out.read_text(encoding="utf-8"))["model"] == "some-model"
    assert "some-model" in capsys.readouterr().out
