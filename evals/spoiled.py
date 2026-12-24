"""What the code around the model does to a true reply in ordinary talk (talk.py): the share it spoils.

kept      he reads the reply as the model gave it
added     he reads it whole, with a line of the bot's own beside it
replaced  he does not read it: something else stands there

talk_before.json holds the outcomes with the guards of two earlier states, talk_now.json those of the code as it is.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections import Counter
from collections.abc import Iterable, Mapping
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from multiprocessing import get_context
from pathlib import Path

from evals import report
from evals.play import play_scripted
from evals.run import MAX_JOBS
from evals.talk import PAIRS, Pair
from evals.tasks import Answer, Task

BEFORE = Path(__file__).with_name("talk_before.json")
NOW = Path(__file__).with_name("talk_now.json")
ABOUT = "What the guards do to each reply of evals/talk.py now; `dayilik eval --write` saves it."
STATES = {"first": "before the gaps were closed", "gaps": "after that", "now": "now"}
KEPT, ADDED, REPLACED = OUTCOMES = ("kept", "added", "replaced")


@dataclass(frozen=True)
class Heard:
    """What came of one pair. changed: the plan is not as it was, though he asked for nothing that it lacked."""

    pair: str
    outcome: str
    shown: tuple[str, ...]
    fired: tuple[str, ...]
    changed: bool = False
    asked_model: bool = True


def _flat(text: str) -> str:
    return " ".join(text.split())


async def hear(pair: Pair, *, guarded: bool = True) -> Heard:
    task = Task(pair.id, pair.kind, pair.said, pair.plan, Answer(pair.reply))
    run = await play_scripted(task, task.answer, guarded=guarded, earlier=pair.earlier)
    seen, reply = _flat(" ".join(run.shown)), _flat(pair.reply)
    outcome = KEPT if seen == reply else ADDED if reply in seen else REPLACED
    return Heard(pair.id, outcome, tuple(run.shown), tuple(sorted(set(run.fired))), run.before != run.after,
                 run.calls.count("assistant") == (2 if pair.earlier else 1))


def _work(n: int) -> Heard:
    return asyncio.run(hear(PAIRS[n]))


def hear_all(jobs: int | None = None) -> list[Heard]:
    """Every pair, in the order they are written."""
    with ProcessPoolExecutor(jobs or min(os.cpu_count() or 1, MAX_JOBS), get_context("spawn"), logging.disable,
                             (logging.CRITICAL,)) as pool:
        return list(pool.map(_work, range(len(PAIRS))))


def outcomes(heard: Iterable[Heard]) -> dict[str, dict[str, str]]:
    return {"now": {h.pair: h.outcome for h in heard}}


def load() -> dict[str, dict[str, str]]:
    """The outcome of every pair in each of STATES."""
    kept = {**json.loads(BEFORE.read_text(encoding="utf-8")), **json.loads(NOW.read_text(encoding="utf-8"))}
    return {state: kept[state] for state in STATES}


def save(made: Mapping[str, Mapping[str, str]]) -> None:
    NOW.write_text(json.dumps({"about": ABOUT, **made}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def new_ones(states: Mapping[str, Mapping[str, str]]) -> int:
    """The replies replaced now and not before the gaps were closed."""
    return sum(now == REPLACED != states["first"][pair] for pair, now in states["now"].items())


def table(states: Mapping[str, Mapping[str, str]]) -> str:
    lines = [f"{'the guards':<30}{'kept':>6}{'a line added':>14}{'replaced':>10}   replaced, 95% interval"]
    for state, name in STATES.items():
        count, pairs = Counter(states[state].values()), len(states[state])
        spoiled = report.share([(outcome == REPLACED, 1) for outcome in states[state].values()])
        lines.append(f"{name:<30}{count[KEPT]:>6}{count[ADDED]:>14}{count[REPLACED]:>10}   {report.percent(spoiled)}"
                     f" of {pairs}")
    return "\n".join([*lines, f"Replaced now and not before the gaps were closed: {new_ones(states)}."])
