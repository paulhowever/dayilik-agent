"""The memory map's data: up to six themes of his own base,
each with up to four short points the code makes, a guide of one line, and the edges fact ↔ subject the code named
(a fact's tags). A point is a label, never a note's or the profile's text: a subject's name, a setting's title, a
topic's name, a note's theme (the subject it names, else its month), or a fact cut by rule (fact_label). Only a
fact-point can be forgotten here (fact_of → memory.forget, through the journal)."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import TYPE_CHECKING, Any

from planner.services import assistant, rights, subjects
from planner.services.chat_actions import memory
from planner.settings import REGISTRY, default_of
from planner.text.dates import MONTH_LOWER
from planner.text.guest_settings import open_keys
from planner.text.subjects import named_in

if TYPE_CHECKING:
    from planner.context import AppContext

TITLE_MAX = 18
POINT_MAX = 40
POINTS = 4  # a theme opens into this many points at most; its count says how many there are
HABIT_KEYS = ("gym_days", "training_time", "lab_day", "classes", "class_links", "myitmo_hide")
FORGETTABLE = frozenset({"fact", "noticed"})
NO_TOPICS = frozenset({"general", "docs"})  # docs is closed to the bot, general is no topic of his
PHRASES = {"study": "учёбу", "habits": "твой режим", "topics": "топики", "notes": "заметки",
           "facts": "твои «запомни»", "noticed": "то, что заметил сам"}
EMPTY = "Пока знаю мало. Напиши «запомни: …» — и здесь появится карта."
URL = re.compile(r"https?://\S+")
ASKED = re.compile(r"^\s*запомни\W*", re.IGNORECASE)
CLAUSE = re.compile(r"[.;!?\n]|,\s+(?:потому|так как|чтобы|если|но)\b")


def clip(text: str, limit: int = POINT_MAX) -> str:
    """One line no longer than `limit`: cut at a word, «…» at the end."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = text[:limit - 1]
    head = head.rsplit(" ", 1)[0] if " " in head else head
    return head.rstrip(" ,;:—-") + "…"


def fact_label(text: str) -> str:
    """A fact by rule: no «запомни:», a link is «ссылка», its first clause only, cut to POINT_MAX."""
    bare = " ".join(URL.sub("ссылка", ASKED.sub("", text)).split())
    first, *rest = CLAUSE.split(bare, maxsplit=1)
    first = first.strip(" ,;:—-")
    more = bool(rest and rest[0].strip(" .;!?,"))  # «зал вт и чт.» has nothing after its full stop
    if first and len(first) < POINT_MAX:
        return first + "…" if more else first  # the rest of the fact is said by the «…»
    return clip(bare)


def point_id(kind: str, key: str) -> str:
    return f"{kind}:{subjects.key(key)}"


def _point(kind: str, key: str, text: str) -> dict[str, Any]:
    return {"id": point_id(kind, key), "text": clip(text), "kind": kind, "forget": kind in FORGETTABLE}


def _theme(tid: str, title: str, count: int, points: list[dict[str, Any]]) -> dict[str, Any] | None:
    return {"id": tid, "title": clip(title, TITLE_MAX), "count": count, "points": points[:POINTS]} if points else None


def _fact_id(fact: dict) -> str:
    return point_id("noticed" if memory.is_inferred(fact) else "fact", str(fact["text"]))


def fact_of(raw: object, pid: str) -> tuple[int, str] | None:
    """The fact a point names: its number in memory.kept and its text (what memory.forget checks), or None."""
    for n, fact in enumerate(memory.kept(raw), 1):
        if _fact_id(fact) == pid:
            return n, str(fact["text"])
    return None


async def _habits(ctx: AppContext) -> dict[str, Any] | None:
    """The settings that are habits and hold his own value: their titles, never the value."""
    keys = [k for k in rights.visible_keys(ctx) if k in HABIT_KEYS and k in REGISTRY]
    if rights.is_person(ctx):
        keys = await open_keys(ctx.kv, keys)
    points = []
    for key in keys:
        value = await ctx.kv.get(key)
        if value and value != default_of(key):
            points.append(_point("habit", key, REGISTRY[key].title))
    return _theme("habits", "Привычки", len(points), points)


async def _topics(ctx: AppContext) -> dict[str, Any] | None:
    """The owner's forum topics by their names; another person has no such theme."""
    if rights.is_person(ctx) or not ctx.forum:
        return None
    found = [t for t in await ctx.topics.all() if t.role and t.role not in NO_TOPICS]
    return _theme("topics", "Топики", len(found), [_point("topic", t.role, t.name) for t in found])


async def _notes(ctx: AppContext, names: list[str]) -> dict[str, Any] | None:
    """His notes by theme: the subject a note names (by code), else the month it was written in; a count each."""
    rows = await assistant.note_rows(ctx, full=True)
    glossary, words = await subjects.glossary(ctx), await subjects.words(ctx)
    themes: Counter[str] = Counter()
    for _, when, text in rows:
        month = MONTH_LOWER[ctx.clock.local(datetime.fromisoformat(str(when))).month - 1]
        themes[named_in(str(text), names, glossary, words) or month] += 1
    points = [_point("note", label, f"{clip(label, POINT_MAX - 6)} · {n}") for label, n in themes.most_common()]
    return _theme("notes", "Заметки", len(rows), points)


def _guide(themes: list[dict[str, Any]]) -> str:
    said = [PHRASES[t["id"]] for t in themes]
    if not said:
        return EMPTY
    listed = said[0] if len(said) == 1 else ", ".join(said[:-1]) + " и " + said[-1]
    return f"Знаю про {listed}."


async def build(ctx: AppContext) -> dict[str, Any]:
    """{guide, themes: [{id, title, count, points: [{id, text, kind, forget}]}], edges: [[fact, subject]]}."""
    facts = memory.kept(await ctx.kv.get("memory_facts"))
    names = await subjects.names(ctx)
    tagged = Counter(tag for f in facts for tag in f.get("tags") or [] if tag in names)
    ordered = sorted(names, key=lambda s: (-tagged[s], s.lower()))  # the subjects his facts name first
    said = [f for f in facts if not memory.is_inferred(f)][::-1]  # the newest first
    noticed = [f for f in facts if memory.is_inferred(f)][::-1]
    found = [
        _theme("study", "Учёба", len(names), [_point("subject", s, s) for s in ordered]),
        await _habits(ctx),
        await _topics(ctx),
        await _notes(ctx, names),
        _theme("facts", "Просил запомнить", len(said),
               [_point("fact", str(f["text"]), fact_label(str(f["text"]))) for f in said]),
        _theme("noticed", "Заметил сам", len(noticed),
               [_point("noticed", str(f["text"]), fact_label(str(f["text"]))) for f in noticed]),
    ]
    themes = [t for t in found if t is not None]
    shown = {p["id"] for t in themes for p in t["points"]}
    edges = [[_fact_id(f), point_id("subject", tag)] for f in facts for tag in f.get("tags") or [] if tag in names]
    return {"guide": _guide(themes), "themes": themes, "edges": [e for e in edges if e[0] in shown and e[1] in shown]}
