"""Split a planner message into segments with stable hashes.

A segment is one actionable piece of text: a line, or a part of a line separated by " / ".
Weekly-plan headers ("ПОНЕДЕЛЬНИК (тренировка)") set a day context for the lines below them.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Sequence

from planner.text.dates import WEEKDAY_NAMES, WEEKDAY_SHORT

_HEADER_RE = re.compile(
    r"^(?P<day>понедельник|вторник|среда|четверг|пятница|суббота|воскресенье)(?![а-яё])(?P<rest>.*)$",
    re.IGNORECASE,
)
# «ПТ», «пт:», «Пт (зал)»: a short weekday is a header only on its own, never «пт сдать лабу».
_SHORT_HEADER_RE = re.compile(
    r"^(?P<day>" + "|".join(WEEKDAY_SHORT) + r")\.?(?P<rest>\s*(?:$|[:\-–—(].*))$", re.IGNORECASE,
)
_BULLET_RE = re.compile(r"^\s*(?:[-–—•*·▪●○◦►▶➤]+\s+|\d{1,2}[.)]\s+|\[[ xXхХ]?\]\s*|[☐☑✅✔]️?\s*)")
_CONTENT_RE = re.compile(r"[0-9a-zа-яё]", re.IGNORECASE)
_SEPARATORS = ":-–—"
# Section labels of a study plan: «сделать:», «задефать/залить», «эта неделя», «когда-то».
_LABEL_WORDS = {
    "сделать", "задефать", "защитить", "залить", "загрузить", "сдать", "дополнительно", "доп", "когда", "то",
    "эта", "этой", "след", "следующая", "неделя", "неделе", "разовые", "дела", "потом", "срочно",
}
_LABEL_WORD_RE = re.compile(r"[а-яё]+")


@dataclass(frozen=True)
class Segment:
    idx: int
    text: str
    hash: str
    day: int | None = None  # weekday (0 = Monday) taken from a plan header
    context: str | None = None  # header line the segment sits under
    struck: bool = False  # fully crossed out with Telegram strikethrough
    heading: bool = False  # a non-day heading such as "РАЗОВЫЕ ДЕЛА:" (context, usually not an item)


def normalize(text: str) -> str:
    t = text.lower().replace("ё", "е")
    t = re.sub(r"\s+", " ", t)
    return t.strip(" .,;:!?-–—…")


def _has_content(text: str) -> bool:
    return bool(_CONTENT_RE.search(text))


def _split_parts(line: str) -> list[tuple[int, str]]:
    """Split on '/' surrounded by spaces, outside brackets. Returns (offset, part) pairs."""
    parts: list[tuple[int, str]] = []
    depth = 0
    start = 0
    for i, ch in enumerate(line):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "/" and depth == 0:
            prev = line[i - 1] if i > 0 else " "
            nxt = line[i + 1] if i + 1 < len(line) else " "
            if prev.isspace() and nxt.isspace():
                parts.append((start, line[start:i]))
                start = i + 1
    parts.append((start, line[start:]))
    result = []
    for off, part in parts:
        stripped = part.strip()
        if stripped:
            result.append((off + (len(part) - len(part.lstrip())), stripped))
    return result


def is_plain_heading(line: str, *, in_day: bool = False) -> bool:
    """'РАЗОВЫЕ ДЕЛА', 'Учёба:', 'задефать/залить' — short label lines without digits.
    in_day: the line sits under a day header, where «⏰ Созвон» is that day's deed, not a section."""
    if len(line) > 40 or any(ch.isdigit() for ch in line):
        return False
    if line.endswith(":"):
        return True
    words = line.split()
    if not in_day and _emoji_led(line) and len(words) == 2 and words[1][:1].isupper():
        return True  # «🎓 Учёба»: an emoji over a section; «💊 купить таблетки» is a deed
    words = _LABEL_WORD_RE.findall(line.lower())
    if words and all(w in _LABEL_WORDS for w in words) and not re.search(r"[a-z]", line, re.IGNORECASE):
        return True
    letters = [ch for ch in line if ch.isalpha()]
    return len(letters) >= 3 and all(ch.isupper() for ch in letters)


def _emoji_led(line: str) -> bool:
    return unicodedata.category(line[0]) == "So"


def _indent(line: str) -> int:
    return len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())


def _opens_block(line: str, rest: list[str]) -> bool:
    """An unindented line whose next line is indented: «эта неделя» over «    го - дз4»."""
    if _indent(line) > 0:
        return False
    nxt = next((r for r in rest if r.strip()), None)
    return nxt is not None and _indent(nxt) > 0 and rest[0].strip() != ""


def _label_like(line: str) -> bool:
    return len(line) <= 30 and not any(ch.isdigit() for ch in line) and len(line.split()) <= 3


def _parse_day_header(line: str) -> tuple[int, list[tuple[int, str]]] | None:
    """Return (weekday, [(offset, remainder)]) when the line is a day header."""
    m = _HEADER_RE.match(line)
    if m:
        word = m.group("day")
        rest_stripped = m.group("rest").strip()
        is_header = (
            word.isupper()
            or not rest_stripped
            or rest_stripped[0] in _SEPARATORS
            or rest_stripped[0] == "("
        )
        if not is_header:
            return None
        weekday = WEEKDAY_NAMES.index(word.lower())
    else:
        m = _SHORT_HEADER_RE.match(line)
        if not m:
            return None
        weekday = WEEKDAY_SHORT.index(m.group("day").lower())
    rest = m.group("rest")
    offset = m.start("rest")
    pieces: list[tuple[int, str]] = []
    body = rest
    lead = len(body) - len(body.lstrip(" " + _SEPARATORS))
    offset += lead
    body = body[lead:]
    if body.startswith("("):
        close = body.find(")")
        if close > 0:
            inner = body[1:close]
            if inner.strip():
                pieces.append((offset + 1 + (len(inner) - len(inner.lstrip())), inner.strip()))
            tail = body[close + 1:]
            tail_lead = len(tail) - len(tail.lstrip(" " + _SEPARATORS))
            pieces.append((offset + close + 1 + tail_lead, tail[tail_lead:]))
        else:
            pieces.append((offset, body))
    else:
        pieces.append((offset, body))
    return weekday, [(o, p) for o, p in pieces if p.strip() and _has_content(p)]


def _struck_ratio(mask: Sequence[bool], start: int, end: int, text: str) -> float:
    total = struck = 0
    for i in range(start, min(end, len(mask))):
        if not text[i].isspace():
            total += 1
            struck += mask[i]
    return struck / total if total else 0.0


def _hash(day: int | None, text: str) -> str:
    key = f"{'' if day is None else day}|{normalize(text)}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def segment_message(
    text: str, struck: Sequence[tuple[int, int]] = (), *, whole: bool = False
) -> list[Segment]:
    """Cut a message into segments. `struck` holds (start, end) char ranges with strikethrough."""
    mask = [False] * len(text)
    for start, end in struck:
        for i in range(max(0, start), min(end, len(text))):
            mask[i] = True

    raw: list[tuple[str, int | None, str | None, bool, bool]] = []  # text, day, context, struck, heading

    if whole:
        body = text.strip()
        if body:
            start = text.find(body)
            raw.append((body, None, None, _struck_ratio(mask, start, start + len(body), text) >= 0.8, False))
    else:
        day: int | None = None
        context: str | None = None
        pos = 0
        lines = text.split("\n")
        for n, line in enumerate(lines):
            line_start = pos
            pos += len(line) + 1
            bullet = _BULLET_RE.match(line)
            cut = bullet.end() if bullet else 0
            body = line[cut:].rstrip()
            lead = len(body) - len(body.lstrip())
            body = body.strip()
            base = line_start + cut + lead
            if not line.strip():
                # A blank line ends a day block: in a weekly plan the lines after the last day
                # (separated by an empty line) are undated tasks, not that day's.
                day = None
                context = None
                continue
            if not body or not _has_content(body):
                continue

            header = _parse_day_header(body)
            if header is not None:
                day, pieces = header
                context = body
                for off, piece in pieces:
                    for p_off, part in _split_parts(piece):
                        a = base + off + p_off
                        raw.append((part, day, context, _struck_ratio(mask, a, a + len(part), text) >= 0.8, False))
                continue

            if day is not None and _emoji_led(body) and body.endswith(":"):
                # «🎓 Учёба:» under «ПОНЕДЕЛЬНИК»: a section of that day, the day goes on
                raw.append((body, None, None, _struck_ratio(mask, base, base + len(body), text) >= 0.8, True))
                continue
            if is_plain_heading(body, in_day=day is not None) or (
                    not bullet and _opens_block(line, lines[n + 1:]) and _label_like(body)):
                day = None
                context = body
                raw.append((body, None, None, _struck_ratio(mask, base, base + len(body), text) >= 0.8, True))
                continue

            for p_off, part in _split_parts(body):
                if not _has_content(part):
                    continue
                a = base + p_off
                raw.append((part, day, context, _struck_ratio(mask, a, a + len(part), text) >= 0.8, False))

    segments: list[Segment] = []
    seen: dict[str, int] = {}
    for idx, (seg_text, day, context, is_struck, heading) in enumerate(raw):
        h = _hash(day, seg_text)
        seen[h] = seen.get(h, 0) + 1
        if seen[h] > 1:
            h = f"{h}~{seen[h]}"
        segments.append(Segment(idx, seg_text, h, day, context, is_struck, heading))
    return segments


def utf16_ranges_to_py(text: str, ranges: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Telegram entity offsets are UTF-16 code units; convert (offset, length) to Python (start, end)."""
    if not ranges:
        return []
    units_to_index: dict[int, int] = {}
    units = 0
    for i, ch in enumerate(text):
        units_to_index[units] = i
        units += 2 if ord(ch) > 0xFFFF else 1
    units_to_index[units] = len(text)
    result = []
    for offset, length in ranges:
        start = units_to_index.get(offset)
        end = units_to_index.get(offset + length)
        if start is not None and end is not None:
            result.append((start, end))
    return result
