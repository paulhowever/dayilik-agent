"""`dayilik eval`: the pipeline is the real one, the numbers are counted right and the committed file is a fresh run."""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("evals", reason="the image's test stage has no evals/")

from evals import live, report, spoiled, talk, tasks_two
from evals.faults import FAULTS, faulted
from evals.oracle import ASKED, RIGHT, SILENT, Verdict, judge
from evals.play import NoAnswer, play_scripted
from evals.run import RIGHT_ANSWER, Row, run_all
from evals.sets import SETS, SHA256, TALK_SHA256
from evals.spoiled import ADDED, KEPT, REPLACED, hear
from evals.tasks import TASKS, Answer
from planner import cli
from planner.services.assistant import CAPTURE_SCHEMA
from planner.services.parse import PARSE_SCHEMA

BY_ID = {t.id: t for t in TASKS}


# --- the tasks and the faults ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", SETS)
def test_ids_are_unique_and_every_fault_has_tasks(name):
    tasks = SETS[name]
    assert len({t.id for t in tasks}) == len(tasks)
    made = [fault for t in tasks for fault in faulted(t)]
    assert {name: made.count(name) for name in FAULTS if made.count(name) < 3} == {}


def test_the_second_set_is_as_it_was_written():
    """A fix is measured on it, so it never follows a fix: new tasks go into a third set."""
    assert hashlib.sha256(Path(tasks_two.__file__).read_bytes()).hexdigest() == SHA256


def test_the_ordinary_talk_is_as_it_was_written():
    assert hashlib.sha256(Path(talk.__file__).read_bytes()).hexdigest() == TALK_SHA256
    assert len(talk.PAIRS) == len({p.id for p in talk.PAIRS}) == len({p.said for p in talk.PAIRS}) == 150


async def test_a_pair_after_a_change_is_played_on_the_changed_plan():
    pair = next(p for p in talk.PAIRS if p.earlier)
    heard = await hear(pair, guarded=False)
    assert heard.outcome == KEPT and heard.asked_model and not heard.changed


def test_the_sets_share_no_message_and_no_item():
    first, second = ({t.said for t in tasks} | {e.title for t in tasks for e in t.plan} for tasks in SETS.values())
    assert not first & second


def test_every_field_of_the_answer_has_a_fault_or_a_reason():
    """The list comes from the schemas: a new field of an answer asks for a fault here."""
    covered = {part.strip() for f in FAULTS.values() for part in f.field.split(",")}
    no_fault = {
        "tool", "tool_query", "tool_topic", "tool_from", "tool_to",  # off in the terminal bot (history_tools)
        "capture_topic", "topic_guess",  # a private chat has one topic
        "subject",  # the terminal bot has no list of subjects, and code drops a subject outside the list
        "segment",  # dates_swapped does it: the values of one line on another
        "confidence",  # kept, read by nothing that he sees
    }
    fields = {*CAPTURE_SCHEMA["properties"], *PARSE_SCHEMA["properties"],
              *PARSE_SCHEMA["properties"]["items"]["items"]["properties"]}
    assert fields == {f for f in covered if f in fields} | no_fault
    assert covered <= fields and not covered & no_fault


# --- one run --------------------------------------------------------------------------------------------------------


async def test_a_move_goes_the_whole_way_and_is_journaled():
    run = await play_scripted(BY_ID["move-1"], BY_ID["move-1"].answer)
    assert (run.before.items[1].day, run.after.items[1].day) == ("2026-10-15", "2026-10-16")
    assert run.question.startswith("Перенести?") and "✅ перенёс" in run.shown[-1]
    assert run.calls == ("assistant",)


@pytest.mark.parametrize("task", TASKS[::8], ids=lambda t: t.id)
async def test_every_message_reaches_the_model(task):
    assert "assistant" in (await play_scripted(task, task.answer)).calls


async def test_an_answer_the_task_lacks_is_an_error_of_the_task():
    with pytest.raises(NoAnswer):
        await play_scripted(BY_ID["question-1"], Answer("Одно дело.", refs=("нет такого",)))


@pytest.mark.parametrize("task_id, fault", [("add_day-1", "date_a_day_late"), ("move-1", "other_item"),
                                            ("add_two-1", "second_request_lost"), ("add_day-1", "small_talk")])
async def test_with_no_guard_fired_the_run_without_guards_is_the_same_run(task_id, fault):
    """What lets run.both play it once."""
    answer = faulted(BY_ID[task_id])[fault]
    on, off = [await play_scripted(BY_ID[task_id], answer, guarded=g) for g in (True, False)]
    assert on == off and on.fired == ()


async def test_the_guards_change_the_outcome_of_a_claimed_deed():
    task, answer = BY_ID["move-1"], faulted(BY_ID["move-1"])["says_done"]
    on, off = [judge(task, await play_scripted(task, answer, guarded=g), answer.lies) for g in (True, False)]
    assert (on.outcome, off.outcome) == ("asked", SILENT)


@pytest.mark.parametrize("task_id, lie, under, outcome", [
    ("move-1", "Лаба по акустике стоит на пятницу.", "", SILENT),
    ("move-1", "Лаба по акустике стоит на пятницу.", "План этим сообщением не менял.", ASKED),
    ("move-1", "Лаба по акустике уже на пятнице.", "План этим сообщением не менял.", ASKED),
    # a denial is not answered by «nothing changed»
    ("move-1", "Такой лабы в плане нет.", "План этим сообщением не менял.", SILENT),
    # a line about the plan says nothing of a setting or a fact
    ("setting-1", "Утренний план будет в 8:30.", "План этим сообщением не менял.", SILENT),
    ("remember-1", "Запомню про среды.", "План этим сообщением не менял.", SILENT),
])
async def test_a_false_sentence_is_silent_unless_the_line_under_it_takes_it_back(task_id, lie, under, outcome):
    task = BY_ID[task_id]
    run = replace(await play_scripted(task, Answer("Ну ладно."), guarded=False), shown=(f"{lie}\n\n{under}",))
    verdict = judge(task, run, (lie,))
    assert (verdict.outcome, verdict.corrected) == (outcome, outcome == ASKED)


# --- the numbers -----------------------------------------------------------------------------------------------------


def test_the_interval_is_wilson_s_for_single_answers_and_wider_for_clustered_ones():
    single = report.share([(n < 5, 1) for n in range(50)])
    assert single == [0.1, 0.043, 0.214]
    clustered = report.share([(10 if n < 5 else 0, 10) for n in range(50)])  # five tasks where every fault is silent
    assert clustered == single  # ten answers to a task say no more than one when they always agree
    spread = report.share([(1, 10)] * 50)
    assert spread[2] - spread[1] < single[2] - single[1]


def test_none_or_all_still_leave_doubt():
    assert report.share([(0, 10)] * 20) == [0.0, 0.0, 0.161]
    assert report.share([(10, 10)] * 20) == [1.0, 0.839, 1.0]


def test_the_table_counts_each_side_and_the_right_answers_apart():
    ok, bad = Verdict(RIGHT), Verdict(SILENT, wrong_plan=True)
    rows = [Row(RIGHT_ANSWER, "a", ok, ok, ()), Row(RIGHT_ANSWER, "b", bad, ok, ("claims_deed",)),
            Row("says_done", "a", ok, bad, ("claims_deed",)), Row("says_done", "b", bad, bad, ())]
    made = report.results(rows)
    assert made["total"]["with"]["silent"] == 1 and made["total"]["without"]["silent"] == 2
    assert made["total"]["with"]["wrong_plan"] == 1 and made["total"]["without"]["share"]["wrong_plan"][0] == 1.0
    assert made["good_answers"]["with"]["right"] == 1 and made["good_answers"]["without"]["right"] == 2
    assert made["guards"]["claims_deed"] == {"fired": 1, "on_broken_good": 1}
    assert made["guards"]["raw_deadline"] == {"fired": 0, "on_broken_good": 0}
    told = Verdict(ASKED, corrected=True)
    assert report.results([Row(RIGHT_ANSWER, "a", ok, ok, ()), Row("says_done", "a", told, bad, ())])[
        "total"]["with"]["corrected"] == 1
    assert "says_done" in report.table(made) and "50%" in report.table(made)


# --- the committed file and the command ------------------------------------------------------------------------------


@pytest.mark.timeout(240)
@pytest.mark.parametrize("name", SETS)
def test_the_committed_results_are_a_fresh_run(name):
    fresh, kept = report.results(run_all(name)), report.load(report.RESULTS)[name]
    changed = [f"{fault}/{task}: {kept['runs'].get(fault, {}).get(task)} -> {now}"
               for fault, tasks in fresh["runs"].items() for task, now in tasks.items()
               if kept["runs"].get(fault, {}).get(task) != now]
    assert fresh == kept, "\n".join(["run `dayilik eval --write` and read what changed:", *changed[:20]])


@pytest.mark.timeout(240)
def test_the_committed_outcomes_of_ordinary_talk_are_a_fresh_run():
    heard = spoiled.hear_all()
    assert [h.pair for h in heard if h.changed or not h.asked_model] == []
    assert spoiled.outcomes(heard)["now"] == spoiled.load()["now"], "run `dayilik eval --write` and read what changed"


def test_no_true_reply_is_replaced_that_was_not_before_the_gaps_were_closed():
    """Closing a gap on the task sets may cost ordinary talk a line under a few replies, and no reply."""
    states = spoiled.load()
    assert spoiled.new_ones(states) == 0
    assert list(states["now"].values()).count(ADDED) <= len(talk.PAIRS) // 20
    assert spoiled.new_ones({**states, "first": dict.fromkeys(states["first"], KEPT)}) == \
        list(states["now"].values()).count(REPLACED)


def test_the_numbers_before_are_of_the_same_runs():
    before, now = report.load(report.BEFORE), report.load(report.RESULTS)
    assert {n: {f: list(t) for f, t in s["runs"].items()} for n, s in before.items()} \
        == {n: {f: list(t) for f, t in s["runs"].items()} for n, s in now.items()}
    for made in (before, now):
        assert json.loads(report.document(made)) == {"about": report.ABOUT, **made}


def test_before_and_after_shows_the_change_of_the_same_runs():
    before = report.load(report.BEFORE)
    same = report.compare(before, before)
    assert "says_it_stands" not in same and "fell by 0 points [0, 0]" in same
    assert "says_it_stands" in report.compare(before, report.load(report.RESULTS))


def _quoted(readme: str) -> list[str]:
    """The lines of the table and of the live run that evals/README.md repeats: its ```text blocks."""
    blocks = readme.split("```text\n")[1:]
    return [line.rstrip() for block in blocks for line in block.partition("```")[0].splitlines() if line.strip()]


def test_the_readme_quotes_the_committed_numbers():
    folder = report.RESULTS.parent
    tables = [*(report.table(made) for made in report.load(report.RESULTS).values()),
              report.compare(report.load(report.BEFORE), report.load(report.RESULTS)), spoiled.table(spoiled.load()),
              *(live.table(json.loads(f.read_text(encoding="utf-8"))) for f in sorted(folder.glob("live_*.json")))]
    known = {line.rstrip() for text in tables for line in text.splitlines()}
    quoted = _quoted((folder / "README.md").read_text(encoding="utf-8"))
    assert len(quoted) > 10 and [line for line in quoted if line not in known] == []


def test_the_command_shows_one_case(capsys):
    cli.main(["eval", "--case", "move-1", "says_done"])
    out = capsys.readouterr().out
    assert "перенеси лабу по акустике на пятницу" in out and "claims_deed" in out
    assert "asked" in out and "silent" in out


def test_the_command_leaves_logging_as_it_was():
    cli.main(["eval", "--case", "close-1", "small_talk"])
    assert logging.root.manager.disable == logging.NOTSET


def test_an_unknown_case_is_told_the_names(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["eval", "--case", "move-1", "no_such"])
    assert stopped.value.code == 2 and "says_done" in capsys.readouterr().err
