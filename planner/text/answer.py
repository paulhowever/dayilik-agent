"""The model's answers as people read them: a list it wrote in one line becomes lines."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from planner.models import ItemType
from planner.text.agenda_lines import dated_lines, due_line, lesson_line, title
from planner.text.dates import fmt_day
from planner.text.study import when, work_url

if TYPE_CHECKING:
    from collections.abc import Iterable

    from planner.clock import Clock
    from planner.models import Item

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


# --- the model picks, the code draws --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Pick:
    item: Item
    day: date | None  # the class's day or the work's date; None for undated work
    lesson: bool  # a class (drawn as /day does) or work (drawn as /dd does)


@dataclass(frozen=True)
class Numbered:
    """The study items as numbered lines for a prompt («#3 пн, 2 нояб · 10:00–11:30 · статистика · пара»), and the
    number of each line → its item, so the model answers with numbers and the code draws them."""

    lines: tuple[str, ...]
    picks: dict[int, Pick] = field(default_factory=dict)

    @classmethod
    def build(cls, clock: Clock, classes: dict[date, list[Item]], work: list[Item]) -> Numbered:
        today = clock.today()
        lines: list[str] = []
        picks: dict[int, Pick] = {}
        for day in sorted(classes):
            for item in classes[day]:
                n = len(lines) + 1
                parts = [fmt_day(day, today), _span(clock, item), " ".join(item.title.split()), "пара"]
                parts += [str(item.meta[k]) for k in ("place", "link") if _shown(item, k)]
                lines.append(f"#{n} " + " · ".join(parts))
                picks[n] = Pick(item, day, lesson=True)
        for item in work:
            n = len(lines) + 1
            due = clock.local(item.start_at).date() if item.start_at is not None else None
            kind = "дедлайн" if item.type == ItemType.DEADLINE else "дело"
            parts = [when(clock, item) or "без даты", " ".join(item.title.split()), kind]
            url = work_url(item)
            lines.append(f"#{n} " + " · ".join([*parts, *([url] if url else [])]))
            picks[n] = Pick(item, due, lesson=False)
        return cls(tuple(lines), picks)

    @classmethod
    def of(cls, rows: Iterable[tuple[str, Pick]]) -> Numbered:
        """Lines a caller wrote itself, «#N » put in front (the owner's plan in «бот»)."""
        lines: list[str] = []
        picks: dict[int, Pick] = {}
        for line, pick in rows:
            n = len(lines) + 1
            lines.append(f"#{n} {line}")
            picks[n] = pick
        return cls(tuple(lines), picks)

    def text(self) -> str:
        return "\n".join(self.lines) or "нет ни пар, ни дел"


def _span(clock: Clock, item: Item) -> str:
    assert item.start_at is not None
    start = clock.local(item.start_at)
    return f"{start:%H:%M}–{clock.local(item.end_at):%H:%M}" if item.end_at else f"{start:%H:%M}"


def _shown(item: Item, key: str) -> bool:
    value = str(item.meta.get(key) or "")
    return bool(value) and (key != "link" or value.startswith(("https://", "http://")))


def picked(refs: Iterable[Any], numbered: Numbered) -> list[Pick]:
    """The lines the model named, once each, in its order; numbers that are no line are dropped."""
    chosen: list[Pick] = []
    for ref in refs:
        if isinstance(ref, str) and ref.strip().lstrip("#").isdigit():  # «"5"», «"#5"»: a model quoting its numbers
            ref = int(ref.strip().lstrip("#"))
        pick = numbered.picks.get(ref) if isinstance(ref, int) and not isinstance(ref, bool) else None
        if pick is not None and pick not in chosen:
            chosen.append(pick)
    return chosen


def render(lead: str, refs: Iterable[Any], numbered: Numbered, clock: Clock, *, limit: int, more: str = "",
           html: bool = False) -> str | None:
    """The answer as Telegram HTML: the model's lead (escaped and tidied; html: already Telegram HTML), then the
    lines it picked drawn as /day and /dd draw them — classes in day blocks (with the work due on such a day), the
    other dated work in a date column, undated work last. Unknown numbers are dropped; past `limit` picks
    «… и ещё N — /dd». None when there is neither a lead nor a pick."""
    chosen = picked(refs, numbered)
    extra = max(0, len(chosen) - limit)
    chosen = chosen[:limit]
    if not html:
        lead = escape(tidy("\n".join(" ".join(line.split()) for line in lead.splitlines() if line.strip())),
                      quote=False)
    blocks = [lead.strip()] if lead.strip() else []
    today = clock.today()
    labels = {today: "Сегодня", today + timedelta(days=1): "Завтра"}
    days: dict[date, list[Item]] = {}
    for pick in chosen:
        if pick.lesson and pick.day is not None:
            days.setdefault(pick.day, []).append(pick.item)
    dated = sorted(((p.day, p.item) for p in chosen if not p.lesson and p.day is not None), key=lambda r: r[0])
    for day, items in sorted(days.items()):
        items.sort(key=lambda i: _span(clock, i))  # «10:00–11:30» sorts as the time does
        head = f"<b>{labels[day]}</b> · {fmt_day(day, today)}" if day in labels else f"<b>{fmt_day(day, today)}</b>"
        lines = [lesson_line(clock, i) for i in items] + [due_line(clock, i) for d, i in dated if d == day]
        blocks.append(f"🗓 {head}\n" + "\n".join(lines))
    dated = [(d, i) for d, i in dated if d not in days]
    if dated:
        blocks.append("\n".join(dated_lines(clock, dated)))
    undated = [title(p.item) for p in chosen if not p.lesson and p.day is None]
    if undated:
        blocks.append("<b>Без даты</b>\n" + "\n".join(undated))
    if not blocks:
        return None
    return "\n\n".join(blocks) + (f"\n… и ещё {extra}" + (f" — {more}" if more else "") if extra else "")
