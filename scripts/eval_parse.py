
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from planner.clock import FixedClock
from planner.config import Settings
from planner.db import Database
from planner.llm import build_llm
from planner.models import IncomingMessage
from planner.repo import GlossaryRepo, UsageRepo
from planner.services.parse import Draft, Parser
from planner.text.dates import fmt_when
from planner.packs.owner import OWNER_GLOSSARY
from planner.text.segment import segment_message
from planner.topics import NOTE_ROLES


def load_samples(path: Path) -> list[dict[str, Any]]:
    samples = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                samples.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise SystemExit(f"{path}:{n}: {exc}") from exc
    return samples


def card_fields(d: Draft) -> dict[str, Any]:
    item = d.item
    return {
        "title": item.title,
        "type": item.type.value,
        "date": item.start_at.date().isoformat() if item.start_at else None,
        "time": None if item.all_day or item.start_at is None else f"{item.start_at:%H:%M}",
    }


@dataclass
class Score:
    ok: int  # expected cards parsed right
    extra: int  # cards nobody expected
    strict: bool  # the whole message right: every expected card and nothing more
    notes: list[str]


def _diffs(exp: dict[str, Any], card: dict[str, Any]) -> list[str]:
    return [k for k in ("type", "date", "time") if k in exp and exp[k] != card[k]]


def score(expected: list[dict[str, Any]], cards: list[dict[str, Any]]) -> Score:
    """Each expected card takes one card once: an exact one first, then any with its title. Leftovers are extra."""
    free = list(range(len(cards)))
    found: list[int | None] = []
    for exp in expected:  # exact matches first, so «тренировка пн» never takes the card «тренировка ср» needs
        title = exp["title"].lower()
        i = next((i for i in free if title in cards[i]["title"].lower() and not _diffs(exp, cards[i])), None)
        if i is not None:
            free.remove(i)
        found.append(i)
    ok, notes = 0, []
    for exp, i in zip(expected, found, strict=True):
        if i is None:
            i = next((i for i in free if exp["title"].lower() in cards[i]["title"].lower()), None)
            if i is not None:
                free.remove(i)
        if i is None:
            notes.append(f"нет карточки «{exp['title']}»")
        elif diffs := _diffs(exp, cards[i]):
            notes.append(f"«{exp['title']}»: " + ", ".join(f"{k} {cards[i][k]} ≠ {exp[k]}" for k in diffs))
        else:
            ok += 1
    notes += [f"лишняя: {cards[i]['type']} «{cards[i]['title']}»" for i in free]
    return Score(ok, len(free), ok == len(expected) and not free, notes)


async def run(path: Path, names: list[str] | None) -> int:
    samples = load_samples(path)
    settings = Settings()
    db = Database(":memory:")
    await db.connect()
    glossary = GlossaryRepo(db)
    await glossary.seed(OWNER_GLOSSARY)
    base = build_llm(settings, UsageRepo(db), FixedClock(datetime.now()))
    available = [n for n in base.paid_order if names is None or n in names]
    if not available:
        print("Нет настроенных провайдеров: заполни GIGACHAT_AUTH_KEY в .env")
        return 1

    totals: dict[str, tuple[int, int, int, int, int]] = {}
    for name in available:
        print(f"\n## {name}\n")
        good = total = extra = right = scored = 0
        llm = build_llm(settings, UsageRepo(db), FixedClock(datetime.now(), settings.tz))  # one LLM per provider
        llm.paid_order = [name]  # this provider only, no fallback
        for i, sample in enumerate(samples, 1):
            when = datetime.fromisoformat(sample.get("date") or datetime.now().isoformat(timespec="minutes"))
            clock = FixedClock(when, settings.tz)
            parser = Parser(llm=llm, glossary=glossary, clock=clock)
            topic = sample.get("topic", "summary")
            msg = IncomingMessage(chat_id=0, msg_id=i, thread_id=None, date=clock.now(), text=sample["text"],
                                  topic=topic)
            segments = segment_message(msg.text, whole=topic in NOTE_ROLES)
            result = await parser.parse(msg, segments, segments)
            cards = [card_fields(d) for d in result.drafts]
            print(f"### {i}. {sample['text'].splitlines()[0][:60]}")
            if result.fallback:
                print(f"- ⚠️ без разбора ({result.fallback})")
            for d, c in zip(result.drafts, cards, strict=True):
                print(f"- {c['type']}: {c['title']} — {fmt_when(d.item.start_at, d.item.end_at, d.item.all_day)}")
            if "expect" in sample:
                s = score(sample["expect"], cards)
                good, total, extra = good + s.ok, total + len(sample["expect"]), extra + s.extra
                right, scored = right + s.strict, scored + 1
                mark = "✅" if s.strict else "❌"
                print(f"- {mark} **{s.ok}/{len(sample['expect'])}**, лишних {s.extra}"
                      + "".join(f"\n  - {n}" for n in s.notes))
            print()
        totals[name] = (right, scored, good, total, extra)

    if any(t[1] for t in totals.values()):
        print("…")
        for name, (right, scored, good, total, extra) in totals.items():
            print(f"| {name} | {right}/{scored} | {good}/{total} | {extra} |")
    await db.close()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("samples", type=Path)
    parser.add_argument("--providers", help="comma-separated (default: all configured; only gigachat exists)")
    args = parser.parse_args()
    names = [n.strip() for n in args.providers.split(",")] if args.providers else None
    sys.exit(asyncio.run(run(args.samples, names)))


if __name__ == "__main__":
    main()
