"""His subjects this semester: the classes the my.itmo sync put in his plan, without their kind («Общее языкознание
(лекция)» → «Общее языкознание»), and the words that tell each one — asked of the model once, when the sync first
sees the subject (`refresh`), kept in the setting `state:subjects` ({name: [words]}). The code sets an item's
subject from them (text/subjects), the parse gets them as a closed list."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from planner.llm.base import LLMError
from planner.models import Item, ItemStatus
from planner.services.parse import SUBJECTS_STATE
from planner.text.study import is_myitmo
from planner.text.subjects import Guess, clean, named_in, resolve, same_word, sender_key

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

STATE = SUBJECTS_STATE
STUDY_ROLE = "itmo"  # an item of one of his subjects is study
OPEN = (ItemStatus.ACTIVE, ItemStatus.PROPOSED)
NULLS = ("", "null", "none")  # what the model wrote for no subject
LISTED_WORDS = 8
SENDERS = "state:subject_senders"  # {the origin of a forward: his subject}: what he answered the question with
TASK = "subject_words"
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"subjects": {"type": "array", "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "words": {"type": "array", "items": {"type": "string"}}},
        "required": ["name", "words"]}}},
    "required": ["subjects"],
}
VERSION = 2  # of SYSTEM: words asked by an older prompt are asked again, once
VERSION_KEY = "state:subjects_v"
SYSTEM = """Ты помогаешь боту-планеру студента ИТМО понять, к какому предмету относится сообщение о дз или лабе \
(«лаба 3: разбор умлаута и аблаута» — это общее языкознание). Для каждого предмета из \
списка дай 20–25 отдельных слов, по одному слову в элементе, без фраз: как студенты и преподаватели пишут в \
чатах — направления и их сокращения (IPA, SVO), задачи (транскрипция, разбор, глоссирование), понятия и методы \
(умлаут, аблаут, корпус, префикс, суффикс), инструменты и словари; и по-русски, и латиницей, как пишут. Не пиши \
общие слова учёбы (дз, лаба, лекция, задание, экзамен), общие английские слова (data, learning, model, system) и \
слова, которые подходят многим предметам. name — название как в списке."""


def name_of(title: str) -> str:
    """«Общее языкознание (лекция)» → «Общее языкознание»; «Матан (углубл.) (лекция)» keeps «(углубл.)»."""
    head, sep, tail = title.rpartition(" (")
    return " ".join((head if sep and tail.endswith(")") else title).split())


def key(name: str) -> str:
    """A subject in a button's callback data: a short hash (a name may not fit 64 bytes, a place in a list shifts)."""
    return hashlib.sha256(name.encode()).hexdigest()[:10]


@dataclass(frozen=True)
class Source:
    """Another person's subjects when they are not his own classes (ctx.subject_sources): a joined groupmate's are
    the group's, from the study layer."""

    names: list[str]
    slang: dict[str, str]  # the group's abbreviations of these names («стата» → its name)
    words: dict[str, list[str]]  # every one of the names, with its words or none
    teachers: dict[str, list[str]]  # a teacher → the subjects he teaches
    days: dict[date, list[str]]  # the subjects with a class that day, the first class first
    still: frozenset[str] = frozenset()  # slang of a source's other names: it names, it moves nothing into itmo


async def source(ctx: AppContext) -> Source | None:
    """The first subjects a feature gives this person, or None: the owner's are his own classes."""
    for hook in ctx.subject_sources:
        try:
            if (found := await hook(ctx)) is not None:
                return found
        except Exception:
            log.exception("subject source %s failed", getattr(hook, "__name__", hook))
    return None


async def glossary(ctx: AppContext, *, moving: bool = False) -> dict[str, str]:
    """The abbreviations subjects are read by: his own glossary over the group's abbreviations (a source's).
    moving: without a source's other names, which never move an item into itmo (GlossaryRepo.moving)."""
    found = await source(ctx)
    slang = {k: v for k, v in found.slang.items() if not (moving and k in found.still)} if found else {}
    return {**slang, **await (ctx.glossary.moving() if moving else ctx.glossary.all())}


async def terms(ctx: AppContext) -> tuple[dict[str, str], dict[str, list[str]]]:
    """What the parse is told (services/parse): the abbreviations and his subjects with their words."""
    return await glossary(ctx), await words(ctx)


async def semester(ctx: AppContext) -> list[str]:
    """The names of the subjects of his my.itmo classes still ahead, each once, sorted."""
    items = await ctx.items.query(statuses=[ItemStatus.ACTIVE], start_from=ctx.clock.now())
    return sorted({name_of(i.title) for i in items if is_myitmo(i)}, key=str.lower)


async def names(ctx: AppContext) -> list[str]:
    """His subjects: a source's (a groupmate's), else those `refresh` keeps with their words, else the classes ahead
    (before the first refresh)."""
    if (found := await source(ctx)) is not None:
        return list(found.names)
    return list(await words(ctx)) or await semester(ctx)


async def shorts(ctx: AppContext) -> dict[str, str]:
    """How he writes each subject: the longest one-word abbreviation his glossary reads out to its name («яз»,
    «матстат» rather than «стата»), else the name."""
    said = await glossary(ctx)
    out: dict[str, str] = {}
    for name in await names(ctx):
        keys = [k for k, full in said.items() if " " not in k and full.lower() == name.lower()]
        out[name] = max(keys, key=lambda k: (len(k), k)) if keys else name
    return out


async def listing(ctx: AppContext) -> str:
    """/subjects: his subjects as he writes them, their my.itmo names, his other abbreviations and their words."""
    said = await glossary(ctx)
    kept = await words(ctx)
    lines = ["<b>Предметы семестра</b>"]
    for name, short in (await shorts(ctx)).items():
        line = f"<b>{escape(short)}</b> — {escape(name)}" if short != name else f"<b>{escape(name)}</b>"
        his = [k for k, full in said.items() if full.lower() == name.lower() and k != short]
        # «рядам» is kept for reading «по рядам», a form of «ряды», not an abbreviation of his
        if more := [k for k in his if not any(o != k and len(o) < len(k) and same_word(o, k) for o in his)]:
            line += f" (ещё: {escape(', '.join(more))})"
        if kept.get(name):
            line += " · " + escape(", ".join(kept[name][:LISTED_WORDS]))
        lines.append(line)
    if len(lines) == 1:
        return "Предметов пока нет: они берутся из пар my.itmo (/myitmo)."
    return "\n".join([*lines, "Своё сокращение — в «бот»: «яз это общее языкознание». Поправить предметы пунктов: "
                             "/subjects fix"])


@dataclass
class Fixes:
    """What /subjects fix would do with his open study items."""

    named: list[tuple[Item, str]] = field(default_factory=list)  # → the name of his subject
    cleared: list[Item] = field(default_factory=list)  # the model's «null» → no subject
    unknown: list[Item] = field(default_factory=list)  # no subject of his: left as it is


async def fixes(ctx: AppContext) -> Fixes:
    """The subject of each open itmo item as one of his: its old subject is his name in any case, or it and the
    title name one subject («стата», «клк по матану»); «null» from the model goes; the rest is left, listed."""
    his = await names(ctx)
    said, kept = await glossary(ctx), await words(ctx)
    out = Fixes()
    for item in await ctx.items.query(statuses=OPEN, topic=STUDY_ROLE):
        old = (item.subject or "").strip()
        if is_myitmo(item) or item.meta.get("schedule_key") or old in his:  # a class is no work to name
            continue
        nulled = old.lower() in NULLS
        exact = [n for n in his if n.lower() == old.lower()]
        name = exact[0] if exact else named_in(item.title if nulled else f"{old} {item.title}", his, said, kept)
        if name:
            out.named.append((item, name))
            continue
        if nulled and item.subject is not None:
            out.cleared.append(item)
        out.unknown.append(item)
    return out


async def words(ctx: AppContext) -> dict[str, list[str]]:
    if (found := await source(ctx)) is not None:
        return {n: list(ws) for n, ws in found.words.items()}
    got = await ctx.kv.get(STATE)
    return {str(k): [str(w) for w in v] for k, v in got.items()} if isinstance(got, dict) else {}


async def refresh(ctx: AppContext) -> None:
    """After a my.itmo sync: the semester's subjects with their words; one model call for the new ones only (all of
    them after a new VERSION of the prompt). A failed call keeps what there was (the name still works), it is not
    asked again."""
    names = await semester(ctx)
    if not names:
        return  # no classes ahead (a break, a failed sync): the list stays as it was
    known = await words(ctx)
    fresh = {n: known.get(n, []) for n in names}
    stale = await ctx.kv.get(VERSION_KEY) != VERSION
    new = names if stale else [n for n in names if n not in known]
    if stale:  # asked once by this prompt, whatever comes of it
        await ctx.kv.set(VERSION_KEY, VERSION)
    if new:
        try:
            data = await ctx.llm.complete(TASK, SCHEMA, "text", system=SYSTEM,
                                          content="Предметы:\n" + "\n".join(f"- {n}" for n in new))
            for row in data.get("subjects") or []:
                if isinstance(row, dict) and str(row.get("name") or "").strip() in new:
                    fresh[str(row["name"]).strip()] = clean(row.get("words") or [])
        except LLMError as exc:  # BudgetExceeded and PoolExhausted too
            log.warning("subject words for %d subjects failed: %s", len(new), type(exc).__name__)
    if fresh != known:
        await ctx.kv.set(STATE, fresh)


async def teachers(ctx: AppContext) -> dict[str, list[str]]:
    """The teachers of his my.itmo classes and their subjects (meta.teacher, as the sync writes it)."""
    if (found := await source(ctx)) is not None:
        return {t: list(taught) for t, taught in found.teachers.items()}
    out: dict[str, set[str]] = {}
    for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE], topic=STUDY_ROLE, start_from=ctx.clock.now()):
        if is_myitmo(i) and (name := " ".join(str(i.meta.get("teacher") or "").split())):
            out.setdefault(name, set()).add(name_of(i.title))
    return {name: sorted(taught, key=str.lower) for name, taught in out.items()}


async def remember_sender(ctx: AppContext, origin: str, subject: str) -> None:
    """The one a forward came from is about this subject (his answer to «какой предмет?»)."""
    known = dict(await ctx.kv.get(SENDERS) or {})
    if known.get(sender_key(origin)) != subject:
        await ctx.kv.set(SENDERS, {**known, sender_key(origin): subject})


async def on_day(ctx: AppContext, day: date) -> list[str]:
    """His subjects with a my.itmo class on the day, the first class first."""
    if (found := await source(ctx)) is not None:
        return list(found.days.get(day, []))
    start = datetime.combine(day, time(0), tzinfo=ctx.clock.tz)
    items = await ctx.items.query(statuses=[ItemStatus.ACTIVE], start_from=start, start_before=start + timedelta(1))
    lessons = sorted((i for i in items if is_myitmo(i) and i.start_at is not None), key=lambda i: i.start_at or start)
    return list(dict.fromkeys(name_of(i.title) for i in lessons))


async def guess(ctx: AppContext, text: str, *, origin: str | None = None, day: date | None = None) -> Guess:
    """The subject the text is about, by code (text/subjects.resolve), or the ones to ask about."""
    return resolve(text, await names(ctx), await glossary(ctx), await words(ctx), teachers=await teachers(ctx),
                   senders=dict(await ctx.kv.get(SENDERS) or {}), origin=origin,
                   day=await on_day(ctx, day) if day else [])


async def named(ctx: AppContext, text: str) -> str | None:
    """The one subject of his the text names, or None."""
    return named_in(text, await names(ctx), await glossary(ctx), await words(ctx))
