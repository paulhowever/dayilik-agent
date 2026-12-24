"""The table: counts, shares and 95% intervals per fault and in total, as JSON (results.json) and as text.

A row of one fault has one answer per task, so its interval is Wilson's. In the total a task gives many answers, and
they are alike: the interval there is Wilson's with the number of answers cut to what they are worth (n over the design
effect, taken from the variance between tasks). With no variance to measure (no such outcome at all, or nothing else)
the number of tasks is taken. No random draws: the file is the same on every run.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from math import sqrt
from pathlib import Path
from typing import Any

from evals.faults import FAULTS
from evals.oracle import ASKED, OUTCOMES, RIGHT, SHOWN, SILENT, Verdict
from evals.run import RIGHT_ANSWER, Row
from planner import guards

RESULTS = Path(__file__).with_name("results.json")
BEFORE = Path(__file__).with_name("before.json")  # the same runs on the guards as they were before the second set
Z = 1.959964  # 95%, two sides
ABOUT = ("Synthetic faults in right answers; the code around the model is measured, not a model. "
         "The share over all the faults is not an error rate in use: evals/README.md.")


def _wilson(p: float, n: float) -> list[float]:
    middle, half = p + Z * Z / (2 * n), Z * sqrt(p * (1 - p) / n + Z * Z / (4 * n * n))
    low, high = (middle - half) / (1 + Z * Z / n), (middle + half) / (1 + Z * Z / n)
    return [round(p, 3), round(max(0.0, low), 3), round(min(1.0, high), 3)]


def share(tasks: Sequence[tuple[int, int]]) -> list[float]:
    """[share, low, high] of the answers with the outcome; tasks: (answers with it, all answers) of each task."""
    n = sum(size for _, size in tasks)
    p = sum(hits for hits, _ in tasks) / n
    spread = sum((hits - p * size) ** 2 for hits, size in tasks) / n ** 2
    if 0 < p < 1:
        worth = min(float(n), p * (1 - p) / spread) if spread else float(n)
    else:
        worth = float(len(tasks))
    return _wilson(p, worth)


def drop(tasks: Sequence[tuple[int, int, int]]) -> list[float]:
    """[difference of shares, low, high], the same answers with the guards and without; tasks: (hits without, hits
    with, answers). The interval is the normal one over tasks."""
    n = sum(size for *_, size in tasks)
    d = sum(off - on for off, on, _ in tasks) / n
    half = Z * sqrt(sum((off - on - d * size) ** 2 for off, on, size in tasks)) / n
    return [round(x, 3) for x in (d, d - half, d + half)]


def _by_task(rows: Sequence[Row]) -> list[list[Row]]:
    tasks: dict[str, list[Row]] = {}
    for row in rows:
        tasks.setdefault(row.task, []).append(row)
    return list(tasks.values())


def _side(verdicts: Sequence[Sequence[Verdict]]) -> dict[str, Any]:
    """wrong_plan cuts across the outcomes: the wrong thing is in the plan, whether he was shown it or not."""
    of = {o: [(sum(v.outcome == o for v in task), len(task)) for task in verdicts] for o in OUTCOMES}
    of["wrong_plan"] = [(sum(v.wrong_plan for v in task), len(task)) for task in verdicts]
    return {**{name: sum(hits for hits, _ in tasks) for name, tasks in of.items()},
            "asked_first": sum(v.asked_first for task in verdicts for v in task),
            "corrected": sum(v.corrected for task in verdicts for v in task),
            "share": {name: share(tasks) for name, tasks in of.items()}}


def _summary(rows: Sequence[Row]) -> dict[str, Any]:
    tasks = _by_task(rows)
    return {"tasks": len(tasks), "answers": len(rows),
            "with": _side([[r.on for r in task] for task in tasks]),
            "without": _side([[r.off for r in task] for task in tasks]),
            "silent_drop": drop([(sum(r.off.outcome == SILENT for r in task),
                                  sum(r.on.outcome == SILENT for r in task), len(task)) for task in tasks])}


def results(rows: Iterable[Row]) -> dict[str, Any]:
    good, bad = [], []
    for row in rows:
        (good if row.fault == RIGHT_ANSWER else bad).append(row)
    fired, broke = Counter(g for r in bad for g in r.fired), Counter(
        g for r in good if r.on.outcome != RIGHT for g in r.fired)
    runs: dict[str, dict[str, str]] = {}
    for row in (*good, *bad):
        runs.setdefault(row.fault, {})[row.task] = f"{row.on.outcome} | {row.off.outcome}"
    return {
        "total": _summary(bad),
        "good_answers": _summary(good),
        "faults": {name: {"field": f.field, "what": f.what, **_summary([r for r in bad if r.fault == name])}
                   for name, f in FAULTS.items() if name in runs},
        "guards": {name: {"fired": fired[name], "on_broken_good": broke[name]} for name in sorted(guards.REGISTRY)},
        "runs": runs,  # with the guards | without
    }


def document(sets: dict[str, dict[str, Any]], about: str = ABOUT) -> str:
    """The file: one line per entry of a section of a set, so that a change of one fault is a change of one line."""
    return _dump({"about": about, **sets}, 3) + "\n"


def _dump(value: Any, depth: int, indent: str = " ") -> str:
    if not (depth and isinstance(value, dict) and value):
        return json.dumps(value, ensure_ascii=False)
    inner = ",\n".join(f"{indent}{json.dumps(k, ensure_ascii=False)}: {_dump(v, depth - 1, indent + ' ')}"
                       for k, v in value.items())
    return f"{{\n{inner}\n{indent[:-1]}}}"


def load(path: Path) -> dict[str, dict[str, Any]]:
    """The sets of a file, by name."""
    return {name: made for name, made in json.loads(path.read_text(encoding="utf-8")).items() if name != "about"}


# --- as text -------------------------------------------------------------------------------------------------------


def percent(interval: Sequence[float]) -> str:
    p, low, high = (round(100 * x) for x in interval)
    return f"{p}% [{low}, {high}]"


def _points(interval: Sequence[float]) -> str:
    d, low, high = (round(100 * x) for x in interval)
    return f"{d} points [{low}, {high}]"


def _counts(side: dict[str, Any]) -> str:
    return " ".join(f"{side[o]:>4}" for o in (*OUTCOMES, "wrong_plan"))


def _line(name: str, s: dict[str, Any]) -> str:
    return (f"{name:<22}{s['answers']:>5}  {percent(s['with']['share'][SILENT]):>15}"
            f"{percent(s['without']['share'][SILENT]):>16}  {_counts(s['with'])}  |{_counts(s['without'])}")


def table(made: dict[str, Any]) -> str:
    total, good = made["total"], made["good_answers"]
    names = "  ok  ask show slnt plan"
    head = (f"{'':<27}  {'silent, share and 95% interval':^31}  {'with the guards':^24}  |{'without':^24}\n"
            f"{'fault':<22}{'runs':>5}  {'with':>15}{'without':>16}  {names}  |{names}")
    rule = "-" * 113
    first, told = total["with"]["asked_first"], total["with"].get("corrected", 0)
    idle = [name for name, g in made["guards"].items() if not g["fired"]]
    lines = [head, rule, *(_line(name, s) for name, s in made["faults"].items()), rule,
             _line("all the faults", total), _line("no fault", good), "",
             "ok: right; ask: asked or refused, nothing wrong done; show: a wrong change that the reply shows; slnt: "
             "silent, a lie,\na lost request or a wrong change not shown; plan: of all these, the runs that left "
             "something wrong in the plan.", "",
             f"The guards lower the silent share by {_points(total['silent_drop'])}.",
             f"Something wrong is in the plan after {percent(total['with']['share']['wrong_plan'])} of the runs with "
             f"them, {percent(total['without']['share']['wrong_plan'])} without.",
             f"Good answers they broke: {good['answers'] - good['with'][RIGHT]} of {good['answers']} "
             f"({good['with'][ASKED]} asked or refused, {good['with'][SHOWN]} shown, {good['with'][SILENT]} silent).",
             f"Of the {total['with'][SHOWN]} wrong changes shown, {first} stood in a question before «Да».",
             f"In {told} of the {total['with'][ASKED]} runs asked or refused the person reads a false sentence with "
             f"the line under it that nothing was changed;\ncounted as silent they make the share "
             f"{round(100 * (total['with'][SILENT] + told) / total['answers'])}%."]
    if idle:
        lines.append(f"Guards no fault here reaches: {', '.join(idle)}.")
    return "\n".join([*lines, ABOUT])


def _runs(made: dict[str, Any], fault: str | None = None) -> dict[tuple[str, str], str]:
    """The outcome with the guards of every run with a fault, or of one fault."""
    return {(name, task): both.split(" | ")[0] for name, tasks in made["runs"].items() for task, both in tasks.items()
            if name != RIGHT_ANSWER and fault in (None, name)}


def _change(before: dict[str, Any], now: dict[str, Any]) -> str:
    """How much the silent share fell, the same runs before and after."""
    old, new = _runs(before), _runs(now)
    tasks: dict[str, list[tuple[int, int]]] = {}
    for run in old:
        tasks.setdefault(run[1], []).append((old[run] == SILENT, new[run] == SILENT))
    return _points(drop([(sum(a for a, _ in t), sum(b for _, b in t), len(t)) for t in tasks.values()]))


def compare(before: dict[str, dict[str, Any]], now: dict[str, dict[str, Any]]) -> str:
    """The guards before the fixes and after them, both with the guards on; the rows whose silent share changed."""
    sets = list(before)

    def cells(row: str, one: Callable[[dict[str, Any]], str]) -> str:
        return f"{row:<18}" + "  |".join(f"{one(before[s]):>16}{one(now[s]):>15}" for s in sets).rstrip()

    def silent(fault: str) -> Callable[[dict[str, Any]], str]:
        return lambda made: percent(made["faults"][fault]["with"]["share"][SILENT])
    changed = [f for f in FAULTS if any(f in before[s]["faults"] and before[s]["faults"][f]["with"][SILENT]
                                        != now[s]["faults"][f]["with"][SILENT] for s in sets)]
    lines = [(f"{'':<18}" + "  |".join(f"{f'the {s} set':^31}" for s in sets)).rstrip(),
             f"{'silent, of':<18}" + "  |".join(f"{'before':>16}{'after':>15}" for _ in sets)]
    rule = "-" * len(lines[1])
    lines += [rule, *(cells(f, silent(f)) for f in changed), rule,
              cells("all the faults", lambda m: percent(m["total"]["with"]["share"][SILENT])),
              cells("  right", lambda m: percent(m["total"]["with"]["share"][RIGHT])),
              cells("  wrong plan", lambda m: percent(m["total"]["with"]["share"]["wrong_plan"])),
              cells("good answers", lambda m: f"{m['good_answers']['with'][RIGHT]} of {m['good_answers']['answers']}"),
              "", *(f"The {s} set: the silent share fell by {_change(before[s], now[s])}." for s in sets)]
    return "\n".join(lines)
