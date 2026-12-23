"""Abbreviation glossary: 'матан = математический анализ' lines from the pinned itmo message. The owner's
abbreviations are not here: they are his pack's seed (the owner's pack, OWNER_GLOSSARY)."""

from __future__ import annotations

import re

# Anyone's: a student's and a job seeker's words, nobody's subjects (every base gets them, the owner's too)
COMMON: dict[str, str] = {
    "кр": "контрольная работа",
    "дз": "домашнее задание",
    "лаба": "лабораторная работа",
    "клк": "коллоквиум",
    "собес": "собеседование",
    "рега": "регистрация",
}

_LINE_RE = re.compile(r"^\s*(?:[-–—•*]\s*)?(?P<short>[^=\n]{1,40}?)\s*=\s*(?P<full>[^=\n]{1,200}?)\s*$")


# A glossary line names an abbreviation, not a task: «дз = задачи 1-5 до пт» is homework, not a definition.
_WHEN_RE = re.compile(r"\d{1,2}[.:/]\d{1,2}|\b(?:пн|вт|ср|чт|пт|сб|вс|сегодня|завтра|послезавтра)\b", re.IGNORECASE)


def _entry(line: str) -> tuple[str, str] | None:
    m = _LINE_RE.match(line)
    if not m:
        return None
    short, full = m["short"].strip(), m["full"].strip()
    if len(short.split()) > 3 or any(ch.isdigit() for ch in short) or _WHEN_RE.search(full):
        return None
    return short.lower(), full


def parse_glossary(text: str) -> dict[str, str]:
    return dict(e for e in (_entry(line) for line in text.splitlines()) if e)


def is_glossary_message(text: str) -> bool:
    """At least two «short = full» lines and 80% of the message: one «x = y» line in a plan is not a glossary."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    matched = sum(1 for ln in lines if _entry(ln))
    return matched >= 2 and matched / len(lines) >= 0.8


def glossary_prompt(entries: dict[str, str]) -> str:
    return "\n".join(f"{k} = {v}" for k, v in sorted(entries.items()))
