"""Study from a file: what a photo or PDF says for the «Учёба» screen —
class links — becomes the actions «Да / Нет» of the chat already applies, offered as one message with one «Да».
The model only reads the file; the code checks every line (his class, an http(s) link, his right to the key). A
guest who joined the owner's group gets the subjects he does not take (study_hide)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from html import escape
from typing import TYPE_CHECKING, Any

from planner.models import ItemStatus
from planner.services import chat_actions, rights, subjects
from planner.services.chat_actions import classes
from planner.services.chat_actions.base import Proposed
from planner.services.chat_actions.memory import class_key, class_titles, lessons_matched
from planner.text.dates import WEEKDAY_KEYS, WEEKDAY_SHORT
from planner.text.ru import clip, with_count
from planner.text.schedule import parse_classes
from planner.text.study import is_myitmo, link_label

if TYPE_CHECKING:
    from aiogram.types import InlineKeyboardMarkup

    from planner.context import AppContext

MAX_LINES = 12  # one message, a screen of lines at most
MAX_CLASSES = 30  # his classes listed for the model, and a timetable's offered at once (a week of them)

_LINK = {"type": "object", "properties": {"class": {"type": "string"}, "url": {"type": "string"}},
         "required": ["class", "url"], "additionalProperties": False}
_CLASS = {"type": "object",
          "properties": {"title": {"type": "string"}, "day": {"type": "string", "enum": list(WEEKDAY_KEYS)},
                         "start": {"type": "string"}, "end": {"type": "string"}},
          "required": ["title", "day", "start", "end"], "additionalProperties": False}
STUDY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"links": {"type": "array", "items": _LINK}, "classes": {"type": "array", "items": _CLASS},
                   "hide": {"type": "array", "items": {"type": "string"}},
                   "lab_day": {"anyOf": [{"type": "string", "enum": list(WEEKDAY_KEYS)}, {"type": "null"}]}},
    "required": ["links", "classes", "hide", "lab_day"],
    "additionalProperties": False,
}

PROMPT = """- study: только для учебного файла (расписание, скрин чата или канала со ссылками на онлайн-пары, \
страница курса), иначе пустые списки. links — ссылки на онлайн-пары (zoom, ktalk, teams, meet…): class — \
название пары ровно из списка «Пары» (с видом в скобках, если вид понятен), url — ссылка целиком. classes — \
пары, которые идут каждую неделю, из расписания: title — название (с видом в скобках, если он есть), \
day — mon…sun, start и end — ЧЧ:ММ; разовые занятия — это items, не classes. hide — только если подпись или \
файл говорят, что пары у него нет или он на неё не ходит: слова из названия пары из списка «Пары» и день пн…вс, \
если назван («чт python лаба»). lab_day — mon…sun, только если подпись или файл называют день, когда он делает \
лабы, иначе null.
- Расписание (doc_type «расписание» или сетка по дням недели): пройди все дни по порядку — пн, вт, ср, чт, пт, сб, \
вс — до правого и нижнего края, ни одной колонки не пропусти. В summary назови каждый день: сколько в нём пар или \
«пусто» («пн 3, вт 2, … вс пусто»); потом выпиши пары каждого дня."""


@dataclass(frozen=True)
class Offer:
    text: str
    kb: InlineKeyboardMarkup | None  # None: only notes, nothing to say «Да» to


async def prompt_lines(ctx: AppContext) -> list[str]:
    """His classes for the model to name links by, a groupmate's the group's subjects (none: no line at all)."""
    titles = sorted(await class_titles(ctx))
    if not titles and (layer := await subjects.source(ctx)) is not None:
        titles = sorted(layer.names)
    return ["", "Пары: " + "; ".join(titles[:MAX_CLASSES])] if titles else []


async def proposals(ctx: AppContext, study: Any) -> tuple[list[Proposed], list[str]]:
    """The actions the file's study block asks for and the lines about what was not taken."""
    if not isinstance(study, dict):
        return [], []
    found: list[Proposed] = []
    notes: list[str] = []
    if rights.can_edit(ctx, "class_links"):
        titles = await class_titles(ctx)
        links = dict(await ctx.kv.get("class_links") or {})
        for raw in list(study.get("links") or [])[:MAX_LINES]:
            if not isinstance(raw, dict):
                continue
            name, url = str(raw.get("class") or "").strip(), str(raw.get("url") or "").strip()
            if not url.startswith(("https://", "http://")) or " " in url or not name:
                continue
            key = name if name in titles else class_key(titles, name)
            if key is None:
                notes.append(f"не нашёл пару «{escape(clip(name, 60))}» в расписании — ссылку не взял")
            elif links.get(key) != url and all(p.arg.partition(" ")[2] != key for p in found):
                found.append(Proposed("class_link", f"{url} {key}"))
    # a groupmate who joined the owner's group has the group's classes (features/study): none of a file are his
    if any(f.name == "schedule" for f in ctx.features) and rights.can_edit(ctx, "classes") and not await _joined(ctx):
        if new := await _new_classes(ctx, list(study.get("classes") or [])):
            found.append(Proposed("add_classes", json.dumps(new[:MAX_CLASSES], ensure_ascii=False)))
            if len(new) > MAX_CLASSES:
                more = with_count(len(new) - MAX_CLASSES, "пара", "пары", "пар")
                notes.append(f"не поместилось: {more} — пришли их отдельным файлом")
    if rights.can_edit(ctx, "myitmo_hide"):
        found += await _hides(ctx, list(study.get("hide") or [])[:MAX_LINES])
    if rights.can_edit(ctx, "study_hide") and await subjects.source(ctx) is not None:
        if hide := await _study_hides(ctx, list(study.get("hide") or [])[:MAX_LINES]):
            found.append(hide)
    day = study.get("lab_day")
    if day in WEEKDAY_KEYS and rights.can_edit(ctx, "lab_day") and await ctx.kv.get("lab_day") != day:
        found.append(Proposed("setting", f"lab_day {json.dumps(day)}"))
    return found[:MAX_LINES], notes


async def lines(ctx: AppContext, found: list[Proposed]) -> list[dict[str, str]]:
    """The Mini App's rows of the proposals: one per class, link, hidden word or
    the lab day, its kind then its value, plain text (the screen escapes it). A groupmate's study_hide is his whole
    new list: only the words he does not hide yet are rows."""
    return [r for r, _, _ in _rows(found, await hidden_words(ctx))]


async def hidden_words(ctx: AppContext) -> set[str]:
    return {str(w) for w in await ctx.kv.get("study_hide") or []}


def _rows(found: list[Proposed], hidden: set[str]) -> list[tuple[dict[str, str], int, Any]]:
    """Each row, the number of its proposal and its piece of it (a class, a word; None: the proposal whole)."""
    out: list[tuple[dict[str, str], int, Any]] = []
    for n, p in enumerate(found):
        if p.kind == "class_link":
            url, _, key = p.arg.partition(" ")
            out.append(({"kind": "link", "head": f"Ссылка · {link_label(url)}", "text": key}, n, None))
        elif p.kind == "add_classes":
            out += [({"kind": "class", "text": c["title"], "head": f"Пара · {_day(c['day'])} {c['start']}–{c['end']}"},
                     n, c) for c in json.loads(p.arg)]
        elif p.kind == "hide_lessons":
            out.append(({"kind": "hide", "head": "Скрыть", "text": p.arg}, n, None))
        elif p.kind == "setting":
            key, _, raw = p.arg.partition(" ")
            value = json.loads(raw)
            if key == "lab_day":
                out.append(({"kind": "lab_day", "head": f"День лаб · {_day(value)}", "text": ""}, n, None))
            elif key == "study_hide":
                out += [({"kind": "hide", "head": "Скрыть", "text": str(w)}, n, w) for w in value
                        if str(w) not in hidden]
    return out


def kept(found: list[Proposed], hidden: set[str], keep: list[int]) -> list[Proposed]:
    """The proposals again from the rows he kept: the classes kept are one add_classes, the words kept one
    study_hide — still one save a key and one my.itmo sync. keep holds row numbers of _rows, checked by the caller."""
    pieces: dict[int, list[Any]] = {}
    for r, (_, n, piece) in enumerate(_rows(found, hidden)):
        if r in keep:
            pieces.setdefault(n, []).append(piece)
    out: list[Proposed] = []
    for n, got in pieces.items():
        p = found[n]
        if p.kind == "add_classes":
            out.append(Proposed(p.kind, json.dumps(got, ensure_ascii=False)))
        elif p.kind == "setting" and p.arg.startswith("study_hide "):
            words = [w for w in json.loads(p.arg.partition(" ")[2]) if str(w) in hidden or w in got]
            out.append(Proposed(p.kind, f"study_hide {json.dumps(words, ensure_ascii=False)}"))
        else:
            out.append(p)
    return out


def _day(key: str) -> str:
    return WEEKDAY_SHORT[WEEKDAY_KEYS.index(key)]


async def _hides(ctx: AppContext, raws: list[Any]) -> list[Proposed]:
    """A my.itmo hide rule per class he marks as not his: the chat's own rule, offered only when it catches a class
    and is not set yet."""
    rules = {str(r) for r in await ctx.kv.get("myitmo_hide") or []}
    out: list[Proposed] = []
    for raw in raws:
        p = chat_actions.normalize("hide_lessons", str(raw))
        if p is None or p.arg in rules or not await lessons_matched(ctx, p.arg):
            continue
        rules.add(p.arg)
        out.append(p)
    return out


async def _joined(ctx: AppContext) -> bool:
    return rights.is_person(ctx) and bool(await ctx.kv.get("study_group"))


async def _study_hides(ctx: AppContext, raws: list[Any]) -> Proposed | None:
    """A groupmate's subjects the file says he does not take: each a subject of his group's the words name (the code's
    rule, services/subjects.named), not hidden yet, added to his study_hide as one setting; None when none is new."""
    words = [str(w) for w in await ctx.kv.get("study_hide") or []]
    new: list[str] = []
    for raw in raws:
        name = await subjects.named(ctx, str(raw))
        word = name.lower() if name else ""
        if word and word not in new and not any(w in word for w in words):
            new.append(word)
    return Proposed("setting", f"study_hide {json.dumps(words + new, ensure_ascii=False)}") if new else None


async def _new_classes(ctx: AppContext, raws: list[Any]) -> list[dict[str, Any]]:
    """The weekly classes of the file that are neither in his setting nor at the same weekday and start in
    my.itmo (those are skipped silently); a broken one is not offered."""
    items = await ctx.items.query(statuses=[ItemStatus.ACTIVE], start_from=ctx.clock.now())
    taken = {(WEEKDAY_KEYS[ctx.clock.local(i.start_at).weekday()], f"{ctx.clock.local(i.start_at):%H:%M}")
             for i in items if is_myitmo(i) and i.start_at is not None}
    have = {classes.same(e) for e in await ctx.kv.get("classes") or [] if isinstance(e, dict)}
    new: list[dict[str, Any]] = []
    for raw in raws:
        if not isinstance(raw, dict):
            continue
        title = clip(" ".join(str(raw.get("title") or "").split()), 80)
        entry = {"title": title, "day": str(raw.get("day") or ""), "start": str(raw.get("start") or "").strip(),
                 "end": str(raw.get("end") or "").strip(), "every": "week"}
        entry["key"] = "file-" + hashlib.sha1(f"{title}|{entry['day']}|{entry['start']}".encode()).hexdigest()[:8]
        slots = parse_classes([entry]) if title else []
        if (not slots or slots[0].start >= slots[0].end or (entry["day"], f"{slots[0].start:%H:%M}") in taken
                or classes.same(entry) in have):
            continue
        have.add(classes.same(entry))
        new.append(entry)
    return new


async def offer(ctx: AppContext, study: Any) -> Offer | None:
    """One message with every line and one «Да / Нет»; None when the file asks for nothing new."""
    found, notes = await proposals(ctx, study)
    if not found and not notes:
        return None
    if not found:
        return Offer("\n".join(f"<i>{n}</i>" for n in notes), None)
    bundle = chat_actions.bundle(found)
    lines = ["<b>Из файла в настройки учёбы:</b>", chat_actions.describe(bundle),
             *(f"<i>{n}</i>" for n in notes), "<b>Добавить?</b>"]
    return Offer("\n".join(lines), await chat_actions.propose(ctx, bundle))
