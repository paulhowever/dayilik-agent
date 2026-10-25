
from __future__ import annotations

import re

SEED: dict[str, str] = {
    "…": "…",
    "…": "…",
    "…": "…",
    "…": "…",
    "…": "…",
    "кр": "контрольная работа",
    "дз": "домашнее задание",
    "лаба": "лабораторная работа",
    "собес": "собеседование",
    "рега": "регистрация",
}

_LINE_RE = re.compile(r"^\s*(?:[-–—•*]\s*)?(?P<short>[^=\n]{1,40}?)\s*=\s*(?P<full>[^=\n]{1,200}?)\s*$")


def parse_glossary(text: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in text.splitlines():
        m = _LINE_RE.match(line)
        if m:
            entries[m["short"].strip().lower()] = m["full"].strip()
    return entries


def is_glossary_message(text: str) -> bool:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    matched = sum(1 for ln in lines if _LINE_RE.match(ln))
    return matched >= 1 and matched / len(lines) >= 0.8


def glossary_prompt(entries: dict[str, str]) -> str:
    return "\n".join(f"{k} = {v}" for k, v in sorted(entries.items()))
