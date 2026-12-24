"""What `dayilik eval` does: the table, the check against results.json, one case told in full, the live mode."""

from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import date
from pathlib import Path

from evals import live, report, spoiled
from evals.run import RIGHT_ANSWER, answers, both, run_all
from evals.sets import FIRST, SETS
from evals.tasks import TASKS, Answer
from planner.cli import has_model, live_settings
from planner.llm import build_llm
from planner.repo.small import UsageRepo


def add_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--jobs", type=int, help="processes (default: one per core, at most 8)")
    parser.add_argument("--set", choices=SETS, help="one of the two task sets (default: both; --case: the first)")
    what = parser.add_mutually_exclusive_group()
    what.add_argument("--write", action="store_true", help="save the numbers to evals/results.json and talk_now.json")
    what.add_argument("--case", nargs=2, metavar=("TASK", "FAULT"),
                      help="one run told in full; without a fault: 'no fault'")
    what.add_argument("--live", action="store_true", help="the configured model answers the first set; no faults")
    parser.add_argument("--minutes", type=float, default=10, help="--live: no new task after this long (10)")
    parser.add_argument("--note", default="", help="--live: the model's version and server, for the file")
    parser.add_argument("--out", type=Path, help="--live: the file for the numbers; without it they are only printed")


def run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    before = logging.root.manager.disable
    logging.disable(logging.CRITICAL)  # a refused answer is logged by the bot, and here most of them are refused
    try:
        _run(parser, args)
    finally:
        logging.disable(before)


def _run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.case:
        return print(_case(parser, args.set or FIRST, *args.case))
    if args.live:
        return _live(parser, args)
    names = [args.set] if args.set else list(SETS)
    kept = report.load(report.RESULTS)
    made = {name: report.results(run_all(name, jobs=args.jobs)) for name in names}
    for name in names:
        print(f"The {name} set\n{report.table(made[name])}\n")
    print(f"The guards before the fixes and now\n{report.compare(_of(report.BEFORE, names), made)}\n")
    talk = {**spoiled.load(), **spoiled.outcomes(spoiled.hear_all(args.jobs))}
    print(f"Ordinary talk with true replies\n{spoiled.table(talk)}\n")
    if args.write:
        spoiled.save({"now": talk["now"]})
        report.RESULTS.write_text(report.document({n: made.get(n) or kept[n] for n in SETS}), encoding="utf-8")
    elif any(made[name] != kept[name] for name in names) or talk != spoiled.load():
        parser.exit(1, "These are not the numbers of evals/results.json and talk_now.json: --write saves them.\n")


def _of(path: Path, names: list[str]) -> dict[str, dict]:
    return {name: made for name, made in report.load(path).items() if name in names}


def live_model(parser: argparse.ArgumentParser) -> tuple[live.MakeLLM, str]:
    """The model of the environment or .env, and its name; the first of LLM_ORDER that is set up."""
    settings = live_settings()
    if not has_model(settings):
        parser.error("no model: set OPENAI_BASE_URL and OPENAI_MODEL, or a model key (.env.example)")
    names = {"anthropic": settings.anthropic_api_key and settings.anthropic_model,
             "gigachat": settings.gigachat_auth_key and settings.gigachat_model,
             "openai": settings.openai_base_url and settings.openai_model}
    order = [n.strip() for n in settings.llm_order.split(",")]
    model = next((names[n] for n in (*order, *names) if names.get(n)), "")
    return lambda db, clock: build_llm(settings, UsageRepo(db), clock), str(model)


def _live(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    make_llm, model = live_model(parser)
    print(f"{model} answers; a paid one is paid for: up to {len(TASKS)} tasks, one to three calls each.")
    rows = asyncio.run(live.run(make_llm, TASKS, minutes=args.minutes))
    made = live.results(rows, model=model, note=args.note, date=date.today().isoformat(),
                        command=f"dayilik eval --live --minutes {args.minutes:g}")
    print("\n" + live.table(made))
    if args.out:
        args.out.write_text(live.dumps(made), encoding="utf-8")


def _case(parser: argparse.ArgumentParser, name: str, task_id: str, fault: str) -> str:
    task = next((t for t in SETS[name] if t.id == task_id), None)
    if task is None:
        parser.error(f"no task {task_id}: {', '.join(t.id for t in SETS[name])}")
    made = answers(task)
    if fault not in made:
        parser.error(f"{task_id} has no fault {fault}: {', '.join(made)}")
    lines = [f"said     {task.said}", *(f"plan     {e.day or 'no date'} {e.time or ''} {e.title}" for e in task.plan)]
    lines += _answer("right", task.answer) + ([] if fault == RIGHT_ANSWER else _answer("faulty", made[fault]))
    for side, (seen, verdict) in zip(("with the guards", "without"), asyncio.run(both(task, made[fault])), strict=True):
        lines += ["", f"{side}: {verdict.outcome}{f' ({verdict.why})' if verdict.why else ''}"]
        lines += [f"fired    {', '.join(seen.fired)}"] if seen.fired else []
        lines += [f"he sees  {text}" for shown in seen.shown for text in shown.splitlines() if text.strip()]
        added = [e for n, e in seen.after.items.items() if n not in seen.before.items]
        changed = [e for n, e in seen.after.items.items() if n in seen.before.items and e != seen.before.items[n]]
        lines += [f"base     new: {entry}" for entry in added] + [f"base     changed: {entry}" for entry in changed]
        lines += [] if added or changed else ["base     the items are as they were"]
    return "\n".join(lines)


def _answer(name: str, answer: Answer) -> list[str]:
    act = f"{answer.act.kind} {answer.act.arg}" if answer.act else "none"
    return [f"{name:<8} text: {answer.text or '-'}; action: {act}; capture: {answer.capture}",
            *(f"{'':<8} line: {deed.line} -> {[vars(r) for r in deed.reads] or 'skipped'}" for deed in answer.deeds)]
