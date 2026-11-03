
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from planner.clock import FixedClock
from planner.models import IncomingMessage
from planner.services.parse import Parser
from planner.text.segment import segment_message
from planner.topics import NOTE_ROLES
from scripts.eval_parse import card_fields, load_samples, score

if TYPE_CHECKING:
    from planner.llm.base import LLM
    from planner.repo import GlossaryRepo


def verdict(sample: dict[str, Any], cards: list[dict[str, Any]]) -> bool:
    """Right: the expected cards exactly (when the owner wrote expect), else anything but the cards taken back."""
    if "expect" in sample:
        return score(sample["expect"], cards).strict
    return not score(sample.get("got") or [], cards).strict


async def replay(samples: list[dict[str, Any]], llm: LLM, glossary: GlossaryRepo, tz: str
                 ) -> tuple[int, int, list[str]]:
    """(right, total, the printed lines); a line names the sample by its number, never by its text."""
    right, out = 0, []
    for i, sample in enumerate(samples, 1):
        clock = FixedClock(datetime.fromisoformat(sample["date"]), tz)
        topic = sample.get("topic") or "summary"
        msg = IncomingMessage(chat_id=0, msg_id=i, thread_id=None, date=clock.now(), text=sample["text"], topic=topic)
        segments = segment_message(msg.text, whole=topic in NOTE_ROLES)
        result = await Parser(llm=llm, glossary=glossary, clock=clock).parse(msg, segments, segments)
        ok = verdict(sample, [card_fields(d) for d in result.drafts])
        right += ok
        out.append(f"{i}. {'✅' if ok else '❌'} ({sample.get('via', '?')}, {sample['date'][:10]})")
    out.append(f"верно {right} из {len(samples)}")
    return right, len(samples), out


async def run(path: Path) -> int:
    from planner.config import Settings
    from planner.db import Database
    from planner.llm import build_llm
    from planner.repo import GlossaryRepo, UsageRepo
    from planner.packs.owner import OWNER_GLOSSARY

    samples = load_samples(path)
    if not samples:
        print("Промахов нет: файл пуст.")
        return 0
    settings = Settings()
    db = Database(":memory:")
    await db.connect()
    glossary = GlossaryRepo(db)
    await glossary.seed(OWNER_GLOSSARY)
    llm = build_llm(settings, UsageRepo(db), FixedClock(datetime.now(), settings.tz))
    if not llm.paid_order:
        print("Нет настроенных провайдеров: заполни GIGACHAT_AUTH_KEY в .env")
        return 1
    _, _, lines = await replay(samples, llm, glossary, settings.tz)
    print("\n".join(lines))
    await db.close()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("misses", type=Path)
    sys.exit(asyncio.run(run(parser.parse_args().misses)))


if __name__ == "__main__":
    main()
