"""The model's answers as people read them: a list it wrote in one line becomes lines."""

from __future__ import annotations

import re

# A date or a time in the model's words: «2 нояб», «12.11», «18:50», «пн», «в среду», «завтра».
_WHEN_RE = re.compile(
    r"\b\d{1,2}[:.]\d{2}\b|\b\d{1,2}\.\d{1,2}\b|\b\d{1,2}\s+(?:янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек)"
    r"|\b(?:пн|вт|ср|чт|пт|сб|вс)\b|\b(?:понедельник|вторник|сред[аеуы]|четверг|пятниц[аеуы]|суббот[аеуы]"
    r"|воскресень[еяю]|сегодня|послезавтра|завтра)", re.IGNORECASE)
_BULLET_RE = re.compile(r"^[•\-*]\s+")  # a bullet the line already has: tidy puts its own
_HEAD_RE = re.compile(r"^(.*?\S):\s+(.+)$")  # «На неделе лабы: 2 нояб — …»; «18:50» has no space after the colon
PARTS = 3  # a list is at least this many parts through «;», two of them with a date: prose rarely is


def _parts(line: str) -> list[str] | None:
    """The parts of a list written in one line through «;», or None for a line that is no such list."""
    parts = [p.strip() for p in line.rstrip().rstrip(";").split(";")]
    if len(parts) < PARTS or not all(parts) or sum(bool(_WHEN_RE.search(p)) for p in parts) < 2:
        return None
    return parts


def run_on(text: str) -> bool:
    """A line of the text is a list through «;» (what tidy splits): the format guard of the tests."""
    return any(_parts(line) for line in text.splitlines())


def tidy(text: str) -> str:
    """A line that lists dated things through «;» becomes a head line (what came before «:») and «•» lines;
    everything else, prose with a «;» too, stays as the model wrote it."""
    if not run_on(text):
        return text  # untouched, to the last newline
    out: list[str] = []
    for line in text.splitlines():
        parts = _parts(line)
        if parts is None:
            out.append(line)
            continue
        indent = line[:len(line) - len(line.lstrip())]
        parts[0] = _BULLET_RE.sub("", parts[0])
        if head := _HEAD_RE.match(parts[0]):
            out.append(f"{indent}{head[1]}:")
            parts[0] = head[2]
        parts[-1] = parts[-1].rstrip(".").removeprefix("и ")
        out += [f"{indent}• {p}" for p in parts]
    return "\n".join(out)
