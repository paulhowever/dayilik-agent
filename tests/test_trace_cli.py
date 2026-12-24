"""`dayilik trace`: the way of one message, printed. No network, no model: recorded answers on a demo plan."""

from __future__ import annotations

import inspect
from datetime import datetime

import pytest

from planner import cli, guards, trace_cli
from planner.services import trace

SAID = "перенеси отчёт на пятницу"


def printed(capsys, *args: str) -> str:
    cli.main(["trace", *args])
    out = capsys.readouterr().out
    assert max(len(line) for line in out.splitlines()) <= 80 and "\x1b" not in out
    return out


def row(out: str, label: str) -> str:
    """The lines under one label, the continuation lines with them."""
    lines = out.splitlines()
    start = next(n for n, line in enumerate(lines) if line.startswith(label))
    end = next((n for n in range(start + 1, len(lines)) if not lines[n].startswith(" ")), len(lines))
    return " ".join(line[11:] for line in lines[start:end])


def test_one_message_from_the_words_to_the_journal(capsys):
    out = printed(capsys, SAID)
    assert SAID in row(out, "message")
    assert "recorded" in row(out, "model") and "1 call" in row(out, "model")
    assert "action = move" in row(out, "proposal")
    assert row(out, "guards").strip() == "none fired"
    assert "[✅ Да]" in row(out, "asked") and "✅ Да" in row(out, "pressed") and "move" in row(out, "executed")
    assert "14.10 → 16.10" in row(out, "journal") and "сдать отчёт по практике" in row(out, "journal")
    assert "перенёс" in row(out, "reply")


def test_a_faulty_answer_of_the_evaluation_shows_its_guard_at_work(capsys):
    out = printed(capsys, "--case", "move-1", "says_done")
    assert "says_done" in row(out, "case") and "Перенёс" in row(out, "proposal")
    assert "claims_deed" in row(out, "guards") and "→ removed" in row(out, "guards")
    assert "no rows" in row(out, "journal") and "Не записал" in row(out, "reply")


def test_a_message_with_no_recorded_answer_is_traced_as_it_goes(capsys):
    out = printed(capsys, "купить слона")
    assert "Это демо" in row(out, "reply") and "no rows" in row(out, "journal")


def test_every_refusing_guard_has_its_before_and_after():
    """A refusing guard gives no value back, so the command has to say what became of what it was given."""
    refusing = {name for name in guards.REGISTRY
                if inspect.signature(getattr(guards, name)).return_annotation == "bool"}
    assert refusing == set(trace_cli.REFUSED)


@pytest.mark.parametrize("name, given, printed_as", [
    ("unlike_the_plan", ("Отчёт стоит на пятницу.", True),
     "«Отчёт стоит на пятницу.» → kept, a line added under it"),
    ("skipped_line", (["сварить варенье"],), "«сварить варенье» → not recorded"),
])
def test_a_guard_of_a_reply_is_printed_once(name, given, printed_as):
    t = trace.Trace(datetime(2026, 10, 12, 10), 1, 1, "x", fired=[(name, given, True)] * 2)
    out = "\n".join(trace_cli.render(t))
    assert f"{name}: {printed_as}" in " ".join(row(out, "guards").split())
    assert out.count(name) == 1


@pytest.mark.parametrize("args", [(), (SAID, "--case", "move-1", "says_done"), ("--case", "move-1", "no_such"),
                                  ("--case", "no-task", "says_done")])
def test_what_to_trace_must_be_said_once(capsys, args):
    with pytest.raises(SystemExit):
        cli.main(["trace", *args])
