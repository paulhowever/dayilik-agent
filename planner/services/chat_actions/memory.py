"""«запомни …», a link for a class, hidden my.itmo classes: what the bot keeps about him and the rules the
my.itmo sync applies."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterable
from datetime import datetime, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.models import ItemStatus
from planner.services.chat_actions.base import Prepared, Proposed
from planner.services.chat_actions.done import _same_word, _words
from planner.services import subjects
from planner.services.setting_save import save_setting
from planner.settings import validate_setting
from planner.text.glossary import COMMON
from planner.text.similar import close_title, title_key
from planner.text.study import is_myitmo, link_label
from planner.text.subjects import GENERIC, named_in

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

MAX_FACTS = 30  # facts he asked to keep; the ones the bot noticed itself have their own ceiling
MAX_INFERRED = 30
REFUSED_DAYS = 30  # a guess he took back is not proposed again
INFERRED = "inferred"  # `source` of a fact the bot noticed; «said» (or no field at all, an old fact) is his own word
# The marks of what he typed himself, [chat, a text's hash, when]: what features/memory may read (it writes them).
OWN = "state:memory_own"
NOTHING_KEPT = "Пока ничего не запоминал. Напиши в «бот», например: «запомни: зал теперь вт и чт»."
# another person's private chat: no «бот» topic and no gym of the owner's
NOTHING_KEPT_PERSON = "Пока ничего не запоминал. Напиши мне, например: «запомни: по средам я занят до 19»."
URL_RE = re.compile(r"https?://[^\s<>«»\"']+")
# «матан это математический анализ», «запомни: матстат = математическая статистика»
ABBREV_RE = re.compile(r"^\s*(?:запомни\W*)?(?P<short>[\wё]{2,15}(?: [\wё]{2,15})?)\s+(?:это|=|—|-)\s+"
                       r"(?P<rest>.+?)[\s.!]*$", re.IGNORECASE)


async def _resync(ctx: AppContext) -> None:
    """A my.itmo sync now, so a new rule (hidden classes, a class link) shows at once."""
    feature = next((f for f in ctx.features if f.name == "myitmo"), None)
    if feature is not None:
        try:
            await feature.sync_job(ctx)  # type: ignore[attr-defined]
        except Exception:  # the rule is saved; the next sync applies it anyway
            log.exception("sync after a new rule failed")


async def link_rule(ctx: AppContext, p: Proposed, message: str) -> Proposed | None:
    """«запомни» with a link and a class of his upcoming my.itmo lessons: the class_links rule for that class —
    «Общее языкознание (лекция)» when the kind is named too, the subject alone (every kind) when not. None: no
    link, or no class or more than one fits (then it stays a fact)."""
    found = URL_RE.findall(message)  # his own words only: a URL in the model's arg may be from anywhere
    if not found:
        return None
    url = found[0].rstrip(".,;:!?)")
    key = class_key(await class_titles(ctx), f"{message} {p.arg}")
    return Proposed("class_link", f"{url} {key}") if key else None


async def class_titles(ctx: AppContext) -> set[str]:
    """The titles of his upcoming my.itmo lessons, «Общее языкознание (лекция)»."""
    items = await ctx.items.query(statuses=[ItemStatus.ACTIVE], start_from=ctx.clock.now())
    return {i.title for i in items if is_myitmo(i)}


def class_key(titles: set[str], words: str) -> str | None:
    """The class_links key the words name: the lesson's title when its every word is said, else its subject alone
    (every kind); None when none or more than one fits. URLs in the words are not words."""
    said = _words(URL_RE.sub(" ", words))

    def named(text: str) -> bool:
        own = _words(text)
        return bool(own) and all(any(_same_word(w, s) for s in said) for w in own)

    full = {t for t in titles if named(t)}
    subjects = {t.rsplit(" (", 1)[0] for t in titles if named(t.rsplit(" (", 1)[0])}  # «Матан (углубл.) (лекция)»
    return next(iter(full)) if len(full) == 1 else next(iter(subjects)) if len(subjects) == 1 and not full else None


def is_inferred(fact: dict) -> bool:
    return fact.get("source") == INFERRED


def kept(raw: object) -> list[dict]:
    """The facts as listed everywhere (/memory, the screen, forget by number): the real ones, his own words first
    (the order is stable inside each kind). Old facts without `source` are his own."""
    facts = [f for f in raw if isinstance(f, dict) and f.get("text")] if isinstance(raw, list) else []
    return sorted(facts, key=is_inferred)


def with_fact(raw: object, fact: dict) -> list[dict]:
    """The list with `fact` added, each kind cut to its own ceiling (the oldest goes); his own words are never
    pushed out by the bot's guesses."""
    facts = kept(raw) + [fact]
    said = [f for f in facts if not is_inferred(f)][-MAX_FACTS:]
    return said + [f for f in facts if is_inferred(f)][-MAX_INFERRED:]


async def fact_tags(ctx: AppContext, text: str) -> list[str]:
    """The subjects of his the text names, by the code (never a model): the tags of the fact."""
    glossary = await ctx.glossary.all()
    return [s for s in await subjects.names(ctx) if named_in(text, [s], glossary)]


async def facts_text(ctx: AppContext) -> str | None:
    facts = kept(await ctx.kv.get("memory_facts"))
    links = dict(await ctx.kv.get("class_links") or {})
    lines = [f"- {f['text']} ({f.get('at', '')})" for f in facts if not is_inferred(f)]
    lines += [f"- ссылка на «{k}» — его {link_label(str(v))}, не из my.itmo (уже стоит в плане)"
              for k, v in links.items()]
    noticed = [f"- {f['text']} ({f.get('at', '')})" for f in facts if is_inferred(f)]
    parts = (["Он просил запомнить:\n" + "\n".join(lines)] if lines else []) \
        + (["Бот заметил сам (может быть неточно, не выдавай за его слова):\n" + "\n".join(noticed)]
           if noticed else [])
    return "\n\n".join(parts) or None


class ListChanged(Exception):
    """The list is not the one he saw (changed from the chat or another tab): nothing was forgotten."""


async def own_marks(ctx: AppContext) -> set[tuple[int, str]]:
    """(chat, a text's hash) of what he typed and the bot may still learn from. An erased fact takes every mark with it
    (forget, forget_all) and so does «Нет» on a «запомнить» card, for what he said up to it: the fact would come back
    from the very words it was made of. What they were is kept nowhere, so all go: two days of unread words at most."""
    no = await ctx.db.fetchval(
        "SELECT MAX(created_at) FROM chat_actions WHERE kind = 'remember' AND state = 'cancelled'")
    marks = await ctx.kv.get(OWN) or []
    return {(m[0], m[1]) for m in marks if no is None or datetime.fromisoformat(m[2]) > datetime.fromisoformat(no)}


async def forget(ctx: AppContext, n: int, text: str | None = None) -> str:
    """Fact n (from 1) out of the list, one journal group /undo takes back. `text` (what he saw at n) must still be
    there, else ListChanged and nothing is touched. Returns the forgotten text; the log never holds it."""
    async with ctx.db.transaction():  # read and written as one step: another writer's fact is not lost
        facts = kept(await ctx.kv.get("memory_facts"))
        if not 1 <= n <= len(facts) or (text is not None and str(facts[n - 1].get("text", "")) != text):
            raise ListChanged
        gone = facts.pop(n - 1)
        await save_setting(ctx, "memory_facts", facts)
        await ctx.kv.set(OWN, [])
        if is_inferred(gone):
            await _note_refused(ctx, [str(gone["text"])])
    return str(gone.get("text", ""))


async def forget_all(ctx: AppContext) -> int:
    """Every fact out, one journal group; how many there were. No refusals: he forgets them, none is said wrong."""
    async with ctx.db.transaction():
        facts = kept(await ctx.kv.get("memory_facts"))
        await save_setting(ctx, "memory_facts", [])
        await ctx.kv.set(OWN, [])
    return len(facts)


def fact_key(text: str) -> str:
    """What «Не то» names a guess by: its button outlives the list's numbers."""
    return hashlib.sha256(text.encode()).hexdigest()[:12]


async def refuse(ctx: AppContext, key: str, text: str | None = None) -> bool:
    """«Не то»: the fact out of the list (in the journal) and refused. `text`: what the pressed line says, so one that
    is not in the list (forgotten, not stored yet) is refused all the same. False: nothing to do, it was pressed."""
    async with ctx.db.transaction():
        facts = kept(await ctx.kv.get("memory_facts"))
        gone = [f for f in facts if fact_key(str(f["text"])) == key]
        if gone:
            await save_setting(ctx, "memory_facts", [f for f in facts if f not in gone])
        words = [str(f["text"]) for f in gone] or ([text] if text and fact_key(text) == key else [])
        new = await _note_refused(ctx, words)
    return bool(gone or new)


async def refused(ctx: AppContext) -> list[dict]:
    """The guesses he took back in the last REFUSED_DAYS."""
    since = (ctx.clock.today() - timedelta(days=REFUSED_DAYS)).isoformat()
    return [f for f in await ctx.kv.get("memory_refused") or [] if str(f.get("at", "")) > since]


async def prune_refused(ctx: AppContext) -> None:
    """The refusals older than REFUSED_DAYS go for good."""
    async with ctx.db.transaction():
        fresh_ones = await refused(ctx)
        if fresh_ones != (await ctx.kv.get("memory_refused") or []):
            await ctx.kv.set("memory_refused", fresh_ones)


async def _note_refused(ctx: AppContext, texts: list[str]) -> bool:
    """Not in the journal: an /undo that meets a list changed since would take back the refusal alone.
    An undone «Не то» puts the fact back; it stays refused as a proposal, which a kept fact never is anyway."""
    have = await refused(ctx)
    new = [t for t in texts if t not in {str(f["text"]) for f in have}]
    if new:
        await ctx.kv.set("memory_refused", [*have, *({"text": t, "at": ctx.clock.today().isoformat()} for t in new)])
    return bool(new)


def _bare(text: str) -> str:
    return " ".join(text.split()).rstrip(".").casefold()


def _same_fact(a: str, b: str) -> bool:
    """One fact in other word forms, or one inside the other; «любит кофе» and «не любит кофе» are two."""
    return close_title(a, b) and ("не" in title_key(a)) == ("не" in title_key(b))


async def fresh(ctx: AppContext, texts: Iterable[str]) -> list[str]:
    """Of the texts proposed, those that are neither kept (said or noticed) nor refused, each once."""
    known = [str(f["text"]) for f in [*kept(await ctx.kv.get("memory_facts")), *await refused(ctx)]]
    new: list[str] = []
    for text in texts:
        if not any(_same_fact(text, k) for k in [*known, *new]):
            new.append(text)
    return new


async def add_inferred(ctx: AppContext, facts: list[dict]) -> int:
    """The bot's guesses into the list, a job's journal group (/undo skips it: «Не то» takes a guess out); how many
    were still new."""
    async with ctx.db.transaction():
        new = await fresh(ctx, [str(f["text"]) for f in facts])
        have = kept(await ctx.kv.get("memory_facts"))
        for fact in facts:
            if fact["text"] in new:
                have = with_fact(have, {**fact, "source": INFERRED})
        if new:
            await save_setting(ctx, "memory_facts", have, background=True)
    return len(new)


async def memory_command(ctx: AppContext, args: str) -> str:
    """/memory — what the bot remembers about him; /memory -2 — forget fact 2; /memory clear — forget all."""
    facts = kept(await ctx.kv.get("memory_facts"))
    arg = args.strip()
    links = dict(await ctx.kv.get("class_links") or {})
    if arg == "clear":
        await forget_all(ctx)
        return "Забыл всё, что ты просил запомнить." + ("\nСсылки на пары остались: /settings class_links off"
                                                       if links else "")
    if arg.startswith("-") and arg[1:].isdigit() and 1 <= int(arg[1:]) <= len(facts):
        return f"Забыл: «{escape(await forget(ctx, int(arg[1:])))}»"
    if not facts and not links:
        return NOTHING_KEPT if ctx.forum else NOTHING_KEPT_PERSON
    parts = []
    if facts:
        lines = [f"{n}. {escape(str(f['text']))}"
                 + (f" <i>(вывел сам, {escape(str(f.get('at', '')))})</i>" if is_inferred(f) else "")
                 for n, f in enumerate(facts, 1)]
        parts.append("🧠 <b>Помню</b>\n" + "\n".join(lines)
                     + "\n<i>/memory -2 — забыть пункт, /memory clear — всё</i>")
    if links:
        lines = [f'• {escape(k)} — <a href="{escape(str(v), quote=True)}">{link_label(str(v))}</a>'
                 for k, v in links.items()]
        parts.append("🔗 <b>Ссылки на пары</b> (вместо my.itmo)\n" + "\n".join(lines)
                     + "\n<i>/settings class_links — править, /settings class_links off — убрать</i>")
    return "\n\n".join(parts)


async def lessons_matched(ctx: AppContext, rule: str) -> list[str]:
    """The upcoming my.itmo lessons a hide rule would catch, as «сб, 31 окт 15:30 Title» (empty: no title fits)."""
    from planner.models import ItemStatus
    from planner.text.dates import fmt_day
    from planner.text.study import hidden_by, is_myitmo

    items = await ctx.items.query(statuses=[ItemStatus.ACTIVE], start_from=ctx.clock.now())
    found = sorted((i for i in items if is_myitmo(i) and i.start_at and hidden_by(i, [rule], ctx.clock.tz)),
                   key=lambda i: i.start_at)  # type: ignore[arg-type,return-value]
    return [f"{fmt_day(ctx.clock.local(i.start_at).date())} {ctx.clock.local(i.start_at):%H:%M} {i.title}"  # type: ignore[arg-type]
            for i in found]


async def prepare_hide(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    """The classes the rule catches, or what to say instead (none: already hidden, or no class fits)."""
    caught = await lessons_matched(ctx, p.arg)
    words = set(p.arg.replace("(", " ").replace(")", " ").split())
    already = [str(r) for r in await ctx.kv.get("myitmo_hide") or [] if set(str(r).split()) <= words]
    if not caught and already:
        return Prepared(f"Такие пары уже скрываю: «{escape(already[0])}» (список: /myitmo hide).")
    if not caught:
        return Prepared(f"Не нашёл пар под «{escape(p.arg)}». Напиши слова из названия пары, как в "
                        "плане, например «чт python лаба», или /myitmo hide …")
    return Prepared(proposed=p, caught=caught)


async def abbrev_rule(ctx: AppContext, message: str) -> Proposed | None:
    """«матан это математический анализ» in his own message: his abbreviation for one subject of his (its name or
    another abbreviation after «это»), a row of his glossary — the code tells the subject by it.
    None: no such message, a kind of work («дз это …»), or no subject or more than one."""
    m = ABBREV_RE.match(message)
    if not m:
        return None
    short = " ".join(m["short"].lower().split())
    if short in COMMON or short in GENERIC:
        return None
    subject = named_in(m["rest"], await subjects.names(ctx), await ctx.glossary.all())
    return Proposed("abbrev", f"{short}\t{subject}") if subject else None


async def prepare_remember(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    """A link for a class (in his own message): the rule the sync applies; an abbreviation of his subject: a row
    of his glossary."""
    return Prepared(proposed=await link_rule(ctx, p, question) or await abbrev_rule(ctx, question) or p)


async def abbrev(ctx: AppContext, p: Proposed) -> str:
    short, _, full = p.arg.partition("\t")
    if (await ctx.glossary.all()).get(short) == full:
        return f"<i>«{escape(short)}» и так = {escape(full)} (список: /glossary)</i>"
    await ctx.glossary.upsert_many({short: full}, "his")
    return f"✅ <i>сокращение «{escape(short)}» = {escape(full)} (список: /glossary)</i>"


async def hide_lessons(ctx: AppContext, p: Proposed) -> str:
    rules = [str(r) for r in await ctx.kv.get("myitmo_hide") or []]
    if p.arg in rules:
        return f"<i>пары «{escape(p.arg)}» и так не показываю (список: /myitmo hide)</i>"
    await save_setting(ctx, "myitmo_hide", [*rules, p.arg])  # journaled: /undo takes it back
    await _resync(ctx)
    return f"✅ <i>скрываю пары «{escape(p.arg)}» (список: /myitmo hide)</i>"


async def class_link(ctx: AppContext, p: Proposed) -> str:
    return "\n".join(await class_links(ctx, [p]))


async def class_links(ctx: AppContext, ps: list[Proposed]) -> list[str]:
    """Several class links (from a file) at once: one save and one my.itmo sync; a line per link."""
    links = dict(await ctx.kv.get("class_links") or {})
    lines: list[str] = []
    changed = False
    for p in ps:
        url, _, key = p.arg.partition(" ")
        if links.get(key) == url:
            lines.append(f"<i>у «{escape(key)}» и так эта ссылка (список: /memory)</i>")
            continue
        links[key] = url
        changed = True
        lines.append(f"✅ <i>ссылка для «{escape(key)}»: {link_label(url)} — в /day, утре и перед парой "
                     "(список: /memory)</i>")
    if changed:
        await save_setting(ctx, "class_links", validate_setting("class_links", links))  # journaled, /undo
        await _resync(ctx)
    return lines


async def remember(ctx: AppContext, p: Proposed) -> str:
    fact = {"text": p.arg, "at": ctx.clock.now().date().isoformat(), "source": "said",
            "tags": await fact_tags(ctx, p.arg)}
    async with ctx.db.transaction():
        facts = kept(await ctx.kv.get("memory_facts"))
        if any(str(f["text"]).casefold() == p.arg.casefold() and not is_inferred(f) for f in facts):
            return "<i>это и так помню (список: /memory)</i>"
        words = _bare(p.arg)  # the same words the bot guessed are his own from now on
        kept_on = [f for f in facts if not (is_inferred(f) and _bare(str(f["text"])) == words)]
        await ctx.kv.set("memory_facts", with_fact(kept_on, fact))
    return "✅ <i>запомнил (список: /memory)</i>"
