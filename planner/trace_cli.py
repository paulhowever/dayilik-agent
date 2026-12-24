"""`dayilik trace`: the way of one message through the planner, printed in 80 columns (services/trace).

A message runs as in `dayilik chat` offline, on a small demo plan with recorded answers. --case takes a task of evals/
and one named fault of the model's answer instead, so a guard is seen at work. A question with «Да» is answered «Да».
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import tempfile
import textwrap
from collections.abc import Callable
from datetime import date, datetime, time
from enum import Enum
from pathlib import Path
from typing import Any

from planner.cli import NOON, chat, demo_settings
from planner.clock import FixedClock
from planner.config import Settings
from planner.db import Database
from planner.llm.base import Call
from planner.models import Item, ItemStatus, ItemType
from planner.repo.items import ItemsRepo
from planner.repo.journal import JournalEntry
from planner.services import trace
from planner.storage import owner_layout

PLAN = Path(__file__).parent / "demo" / "plan.json"  # what is in the plan before the message
YES = "✅ Да"
WIDTH, LABEL = 80, 11
MODELS = {"assistant": "chat model", "parse": "parser model"}
FIELDS = {"text": "text", "action": "action", "action_arg": "arg", "capture": "capture", "capture_topic": "topic",
          "capture_lines": "lines", "refs": "refs", "tool": "tool"}
NOTHING = (None, "", "none", "no", [])
# A refusing guard gives no value back: what it was given → what became of it
REFUSED: dict[str, Callable[[tuple[Any, ...]], tuple[object, str]]] = {
    "claims_deed": lambda a: (a[0], "removed"),
    "unlike_the_plan": lambda a: (a[0], "kept, a line added under it"),
    "skipped_line": lambda a: ("; ".join(a[0]), "not recorded"),
    "kept_fact": lambda a: ("no action", "remember"),
    "second_request": lambda a: ("the news beside the action", "not recorded"),
    "news_of_a_move": lambda a: ("a new item", "a move of the one in the plan"),
    "news_twin": lambda a: (a[0], "not recorded"),
    "note_in_his_words": lambda a: (a[1], "the message as it is"),
    "item_twice": lambda a: ("one item twice", "once"),
    "piece_of_a_deed": lambda a: (a[0], "dropped"),
    "lost_line": lambda a: ("a line the model skipped", "kept as written"),
}


def add_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("message", nargs="?", help="what to say to the bot, e.g. \"перенеси отчёт на пятницу\"")
    parser.add_argument("--case", nargs=2, metavar=("TASK", "FAULT"),
                        help="a task of evals/ with a faulty model answer, e.g. move-1 says_done")


def run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if (args.message is None) == (args.case is None):
        parser.error("give a message or --case TASK FAULT, one of the two")
    before = logging.root.manager.disable
    logging.disable(logging.CRITICAL)  # a refused answer is logged by the bot: the trace says it better
    try:
        head, traces = _case(parser, *args.case) if args.case else ([], _message(args.message))
    finally:
        logging.disable(before)
    print("\n".join([*head, *(line for t in traces for line in render(t))]))


def _message(said: str) -> list[trace.Trace]:
    with tempfile.TemporaryDirectory(prefix="dayilik-") as folder:
        return asyncio.run(_talk(demo_settings(folder), said))


async def _seed(settings: Settings) -> None:
    clock = FixedClock(NOON, settings.tz)
    db = Database(owner_layout(settings).db)
    await db.connect()
    try:
        for entry in json.loads(PLAN.read_text(encoding="utf-8")):
            day, at = entry.get("date"), entry.get("time")
            start = datetime.fromisoformat(f"{day}T{at or '00:00'}").replace(tzinfo=clock.tz) if day else None
            await ItemsRepo(db, clock).insert(Item(
                type=ItemType(entry["type"]), title=entry["title"], status=ItemStatus.ACTIVE, topic="summary",
                start_at=start, all_day=bool(day and not at)))
    finally:
        await db.close()


async def _talk(settings: Settings, said: str) -> list[trace.Trace]:
    await _seed(settings)
    shown: list[str] = []
    typed = [said]

    async def read() -> str | None:
        if typed:
            return typed.pop()
        if shown and f"[1] {YES}" in shown[-1]:  # the question is the last thing on screen: «Да»
            return "1"
        return None

    with trace.heard() as traces:
        await chat(settings, read, shown.append, recorded=True)
    return traces


def _case(parser: argparse.ArgumentParser, task_id: str, fault: str) -> tuple[list[str], list[trace.Trace]]:
    try:
        from evals.faults import FAULTS
        from evals.play import play_scripted
        from evals.run import answers
        from evals.tasks import TASKS
    except ImportError as exc:  # evals/ is not next to the package
        parser.error(f"no evals/ here, run it from the repository ({exc})")
    task = next((t for t in TASKS if t.id == task_id), None)
    if task is None:
        parser.error(f"no task {task_id}: {', '.join(t.id for t in TASKS)}")
    made = answers(task)
    if fault not in made:
        parser.error(f"{task_id} has no fault {fault}: {', '.join(made)}")

    async def play() -> list[trace.Trace]:
        with trace.heard() as traces:
            await play_scripted(task, made[fault])
        return traces

    what = FAULTS[fault].what if fault in FAULTS else "the right answer"
    plan = [f"{entry.title}, {entry.day or 'no date'} {entry.time or ''}".strip() for entry in task.plan]
    return _block("case", f"{task_id}, {fault}: {what}") + _block("plan", *plan), asyncio.run(play())


def _block(label: str, *texts: str) -> list[str]:
    """The texts under one label, wrapped to the width."""
    parts = [part for text in texts for part in textwrap.wrap(" ".join(text.splitlines()), WIDTH - LABEL)]
    return [f"{label if n == 0 else '':<{LABEL}}{part}" for n, part in enumerate(parts)]


def _value(value: object) -> str:
    if value is None:
        return "none"
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return f"{value:%H:%M}"
    return f"«{value}»" if isinstance(value, str) else str(value)


def _guard(name: str, given: tuple[object, ...], back: object) -> str:
    if name in REFUSED:
        before, became = REFUSED[name](given)
        return f"{name}: {_value(before)} → {became}"
    return f"{name}: {_value(given[0])} → {'refused' if back is True else _value(back)}"


def _proposal(call: Call) -> list[str]:
    answer = call.answer
    if answer is None:
        return [f"{MODELS.get(call.task, call.task)} gave no answer"]
    if call.task == "parse":
        lines = []
        for item in (i for i in answer.get("items") or [] if isinstance(i, dict)):
            when = " ".join(str(item[k]) for k in ("date", "start_time") if item.get(k)) or "no date"
            stage = f", stage {item['stage']}" if item.get("stage") else ""
            lines.append(f"item = {item.get('type')} «{item.get('title')}», {when}{stage}")
        return lines
    return [f"{label} = {answer[key]}" for key, label in FIELDS.items() if answer.get(key) not in NOTHING]


def _request(call: Call) -> str:
    prompt, completion = call.usage.get("prompt"), call.usage.get("completion")
    tokens = f"{prompt}+{completion} tokens" if prompt is not None else "tokens not reported"
    who = "/".join(str(x) for x in (call.provider, call.usage.get("model")) if x)
    return f"{call.task}: {who}, {call.ms} ms, {tokens}"


def _day(value: str | None, snapshot: dict[str, Any]) -> str:
    if not value:
        return "none"
    at = datetime.fromisoformat(value)
    return f"{at:%d.%m}" if snapshot.get("all_day") else f"{at:%d.%m %H:%M}"


def _journal(row: JournalEntry) -> str:
    before, after = row.before or {}, row.after or {}
    title = f"{row.action} «{after.get('title') or after.get('key')}»"
    if row.before is None:
        start = after.get("start_at")
        return f"{title}  {after.get('type')}, {_day(start, after) if start else 'no date'}"
    changed = [f"{key} {_day(before.get(key), before)} → {_day(after.get(key), after)}" if key.endswith("_at")
               else f"{key} {before.get(key)} → {after.get(key)}"
               for key in ("title", "type", "status", "topic", "stage", "start_at", "end_at")
               if before.get(key) != after.get(key)]
    return f"{title}  {', '.join(changed)}"


def _route(t: trace.Trace) -> str:
    steps = ["message", *dict.fromkeys(MODELS.get(c.task, c.task) for c in t.calls)]
    steps += [] if t.calls else ["code, no model"]
    steps += ["question with a button"] if t.asked() else []
    steps += t.pressed
    steps += ["plan changed" if t.rows else "plan as it was"]
    return " → ".join(steps)


def render(t: trace.Trace) -> list[str]:
    calls = f"{len(t.calls)} call{'' if len(t.calls) == 1 else 's'}"
    proposal = [line for c in t.calls for line in _proposal(c)]
    guards = list(dict.fromkeys(_guard(*change) for change in t.fired))
    asked = [line for s in t.asked() for line in (s.text, " ".join(f"[{label}]" for label, _ in s.buttons))]
    pressed = [f"{', '.join(t.pressed)} (this command presses it)"] if t.pressed else []
    rows = [_journal(row) for row in t.rows]
    parts = (("message", [t.said]), ("route", [_route(t)]), ("model", [calls, *map(_request, t.calls)]),
             ("proposal", proposal or ["none"]), ("guards", guards or ["none fired"]),
             ("asked", asked or ["nothing"]), ("pressed", pressed), ("executed", t.executed),
             ("journal", rows or ["no rows: the plan is as it was"]), ("reply", t.replies() or ["nothing"]))
    return [line for label, texts in parts for line in _block(label, *texts)]
