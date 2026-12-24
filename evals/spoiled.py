
from __future__ import annotations

import asyncio
import logging
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from multiprocessing import get_context

from evals.play import play_scripted
from evals.run import MAX_JOBS
from evals.talk import PAIRS, Pair
from evals.tasks import Answer, Task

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
