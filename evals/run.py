"""Every task with its right answer and with every fault, with the guards and without: the raw outcomes."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from multiprocessing import get_context

from evals.faults import FAULTS, faulted
from evals.oracle import Run, Verdict, judge
from evals.play import play_scripted
from evals.sets import FIRST, SETS
from evals.tasks import Answer, Task

RIGHT_ANSWER = "no fault"
MAX_JOBS = 8


@dataclass(frozen=True)
class Row:
    """One answer to one task, handled with the guards (on) and without them (off)."""

    fault: str
    task: str
    on: Verdict
    off: Verdict
    fired: tuple[str, ...]


def answers(task: Task) -> dict[str, Answer]:
    return {RIGHT_ANSWER: task.answer, **faulted(task)}


async def both(task: Task, answer: Answer) -> list[tuple[Run, Verdict]]:
    """With the guards, then without. A guard that did not fire let the model's value through, as it does when it is
    off: with none fired the second run is the first one, and it is not played again (tests/test_eval.py plays some)."""
    guarded = await play_scripted(task, answer)
    bare = await play_scripted(task, answer, guarded=False) if guarded.fired else guarded
    return [(run, judge(task, run, answer.lies)) for run in (guarded, bare)]


async def _of_task(task: Task, faults: frozenset[str]) -> list[Row]:
    rows = []
    for fault, answer in answers(task).items():
        if not faults or fault in faults:
            (guarded, on), (_, off) = await both(task, answer)
            rows.append(Row(fault, task.id, on, off, tuple(sorted(set(guarded.fired)))))
    return rows


def _work(given: tuple[str, int, frozenset[str]]) -> list[Row]:
    name, n, faults = given
    return asyncio.run(_of_task(SETS[name][n], faults))


def run_all(name: str = FIRST, faults: Iterable[str] = (), jobs: int | None = None) -> list[Row]:
    """The set `name`, in the order of FAULTS, then of its tasks, whatever process finished first. faults: these
    only."""
    jobs = jobs or min(os.cpu_count() or 1, MAX_JOBS)
    given = [(name, n, frozenset(faults)) for n in range(len(SETS[name]))]
    if jobs == 1:
        rows = [row for one in map(_work, given) for row in one]
    else:
        with ProcessPoolExecutor(jobs, get_context("spawn"), logging.disable, (logging.CRITICAL,)) as pool:  # quiet
            rows = [row for one in pool.map(_work, given) for row in one]
    order = {fault: n for n, fault in enumerate((RIGHT_ANSWER, *FAULTS))}
    return sorted(rows, key=lambda row: order[row.fault])  # stable: the tasks keep their order
