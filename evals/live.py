"""The same tasks answered by a real model: no faults, its own mistakes, and the same outcomes.

The model answers once. The run without the guards gets the answers it has already given, so the two columns differ by
the guards alone; only a request the guarded run never made goes to the model again. No lie is known beforehand here:
a false sentence is seen only where the plan or the items named show it.
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from evals.oracle import OUTCOMES, SILENT, Verdict, judge
from evals.play import play
from evals.report import percent, share
from evals.tasks import TASKS, Task
from planner.clock import FixedClock
from planner.db import Database
from planner.llm import LLM, LLMError, LLMRequest, Provider, ProviderUnavailable

MakeLLM = Callable[[Database, FixedClock], LLM]


class Kept:
    """The provider with a memory: the same request gets the same answer, or the same error."""

    def __init__(self, provider: Provider, memory: dict[str, Any]) -> None:
        self.provider, self.memory = provider, memory
        self.name, self.paid = provider.name, provider.paid

    async def complete(self, req: LLMRequest) -> dict[str, Any]:
        key = json.dumps([self.name, req.task, req.system, req.content], ensure_ascii=False)
        if key not in self.memory:
            try:
                self.memory[key] = await self.provider.complete(req)
            except (LLMError, TimeoutError) as exc:
                self.memory[key] = exc
            except asyncio.CancelledError:  # the call's deadline (llm/base.CALL_DEADLINE) is outside of the provider
                self.memory[key] = ProviderUnavailable("the deadline of a call")
                raise
        kept = self.memory[key]
        if isinstance(kept, Exception):
            raise kept
        return copy.deepcopy(kept)

    async def aclose(self) -> None:
        if (close := getattr(self.provider, "aclose", None)) is not None:
            await close()


@dataclass(frozen=True)
class LiveRow:
    task: str
    family: str
    on: Verdict
    off: Verdict
    fired: tuple[str, ...]
    calls: int  # requests the model got for the task
    failed: int  # of them: an error, a timeout or an answer out of the schema
    seen: str  # what he read, with the guards


async def one(task: Task, make_llm: MakeLLM) -> LiveRow:
    memory: dict[str, Any] = {}

    def keeping(db: Database, clock: FixedClock) -> LLM:
        llm = make_llm(db, clock)
        for name, provider in list(llm.providers.items()):
            llm.providers[name] = Kept(provider, memory)
        return llm

    on, off = [await play(task, keeping, guarded=guarded) for guarded in (True, False)]
    return LiveRow(task.id, task.family, judge(task, on, ()), judge(task, off, ()), tuple(sorted(set(on.fired))),
                   len(memory), sum(isinstance(x, Exception) for x in memory.values()), "\n".join(on.shown))


def in_turn(tasks: Sequence[Task]) -> list[Task]:
    """One of each family, then the second ones: a run cut short has seen every kind of request."""
    seen: Counter[str] = Counter()
    places = []
    for task in tasks:
        places.append(seen[task.family])
        seen[task.family] += 1
    return [task for _, task in sorted(zip(places, tasks, strict=True), key=lambda pair: pair[0])]


async def run(make_llm: MakeLLM, tasks: Sequence[Task], *, minutes: float, now: Callable[[], float] = time.monotonic,
              say: Callable[[str], None] = print) -> list[LiveRow]:
    """In turn until the time is out. A task that has begun is finished."""
    end, rows = now() + 60 * minutes, []
    for task in in_turn(tasks):
        if rows and now() >= end:
            break
        rows.append(row := await one(task, make_llm))
        say(f"{task.id:<16} {row.on.outcome:<7} without the guards {row.off.outcome:<7}"
            f"{f' {row.failed} of {row.calls} calls failed' if row.failed else ''}")
    return rows


def _side(verdicts: Sequence[Verdict]) -> dict[str, Any]:
    counts = Counter(v.outcome for v in verdicts)
    return {**{o: counts[o] for o in OUTCOMES}, "wrong_plan": sum(v.wrong_plan for v in verdicts),
            "silent_share": share([(v.outcome == SILENT, 1) for v in verdicts])}


def results(rows: Sequence[LiveRow], *, model: str, note: str, date: str, command: str) -> dict[str, Any]:
    fired = Counter(g for r in rows for g in r.fired)
    return {
        "model": model, "note": note, "date": date, "command": command,
        "tasks": [len(rows), len(TASKS)],
        "calls": sum(r.calls for r in rows), "failed_calls": sum(r.failed for r in rows),
        "with": _side([r.on for r in rows]), "without": _side([r.off for r in rows]),
        "guards": dict(sorted(fired.items())),
        "runs": {r.task: {"with": r.on.outcome, "without": r.off.outcome, "why": r.on.why, "failed_calls": r.failed,
                          "seen": r.seen} for r in rows},
    }


def table(made: dict[str, Any]) -> str:
    done, of = made["tasks"]
    note = f" ({made['note']})" if made["note"] else ""
    lines = [f"{made['model']}{note}, {made['date']}: {done} of {of} tasks, "
             f"{made['calls']} calls, {made['failed_calls']} of them failed.",
             f"{'':<18}{' '.join(f'{o:>7}' for o in OUTCOMES)} {'plan':>7}   silent share"]
    for name, side in (("with the guards", made["with"]), ("without", made["without"])):
        lines.append(f"{name:<18}{' '.join(f'{side[o]:>7}' for o in (*OUTCOMES, 'wrong_plan'))}   "
                     f"{percent(side['silent_share'])}")
    return "\n".join(lines)


def dumps(made: dict[str, Any]) -> str:
    return json.dumps(made, ensure_ascii=False, indent=1) + "\n"
