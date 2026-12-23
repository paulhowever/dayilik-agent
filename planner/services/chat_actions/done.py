"""«сдал лабу по стате»: the open plan item the model's words name, «Закрыть?» and «Да»."""

from __future__ import annotations

import os
import re
from difflib import SequenceMatcher
from dataclasses import dataclass, field
from datetime import date, datetime
from html import escape
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple
from uuid import uuid4

from planner.models import STAGE_LABELS, Item, ItemStatus, ItemType, Stage
from planner.services import capture, subjects
from planner.services.actions import NEXT_STAGE
from planner.services.agenda import hhmm, local_day
from planner.services.chat_actions.base import _WORD_RE, WORD_SYNONYMS, Prepared, Proposed
from planner.text.dates import WEEKDAY_SHORT, fmt_day, month_index
from planner.text.deadlines import _FILLER
from planner.text.subjects import named_in
from planner.topics import NO_LLM_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext

DONE_SCORE = 0.5  # of two or more significant words, more than this share must be in the title; one word, all of it
# «закрой», «сдал», «залил», «полностью»: the message closes the item whatever stage it is at;
# «сделал», «задефал» walk the stage instead
CLOSE_RE = re.compile(r"(?<![\wё])(?:закр\w*|сдал\w*|залил\w*|полностью)", re.IGNORECASE)
_NOT_CLOSE_RE = re.compile(rf"(?<![\wё])не\s+(?:[\wё]+\s+)?{CLOSE_RE.pattern}", re.IGNORECASE)  # «не надо закрывать»
CLOSE_MARK = ":close"


def _words(text: str) -> list[str]:
    words = (w.replace("ё", "е") for w in _WORD_RE.findall(text.lower()))
    return [WORD_SYNONYMS.get(w) or w for w in words if len(w) >= 2]


def _same_word(a: str, b: str) -> bool:
    """One word in two forms: «лабу» and «лаба», «стате» and «статистика», «вычгему» and «вычгем»."""
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    common = len(os.path.commonprefix([a, b]))
    return common >= max(3, min(len(a), len(b)) - 2)


def _near(word: str, glued: str) -> bool:
    return len(word) >= 5 and SequenceMatcher(None, word, glued).ratio() >= 0.8


def _score(words: list[str], title: str, subject: str = "", *, said: str = "") -> float:
    """The share of the significant words (not «дз», «лаба», «по»: a subject like «тв» or «ос» is one) in the title
    or its subject; a matched filler word only breaks a tie. One word must be in the title itself (the subject alone
    names nothing). Of two or more words more than half must be named, or the words must name half of the title's own
    («отчёт по практике» → «практика»); «написать по практике» names a third of «КР по матану на практике»."""
    have, subj = _words(title), _words(subject)
    glued = [a + b for a, b in pairwise(have)]  # «вычгем» is «вч гему» spelled apart

    def in_title(w: str) -> bool:
        return any(_same_word(w, t) for t in have) or any(_near(w, g) for g in glued)

    found = [(w, in_title(w), in_title(w) or any(_same_word(w, t) for t in subj)) for w in words]
    real = [(w, t, hit) for w, t, hit in found if w not in _FILLER and not w.startswith("лаб")]
    if not any(t for _, t, _ in real):
        return 0.0  # «дз» alone, or only the subject, names nothing
    share = sum(hit for *_, hit in real) / len(real)
    if len(real) >= 2 and share <= DONE_SCORE:
        named = [t for t in have if t not in _FILLER and not t.startswith("лаб")]
        unsaid = [t for t in named if not any(_same_word(w, t) or _near(w, t) for w, *_ in real)]
        if len(unsaid) * 2 > len(named):
            return 0.0  # «сдать реферат» names half of «реферат по истории»; «написать по практике», a third of a КР
        # what is unsaid of the title may only be what it is about, and the words' own extra word not that
        about, own_about = _about(title), _about(said) if said else _about_words(words)  # said: «в», «к» kept
        if any(t not in about for t in unsaid) or unsaid and any(w in own_about for w, _, hit in real if not hit):
            return 0.0  # «купить молоко» is no «купить хлеб», «отчёт по истории» no «отчёт по практике»
    return share + 0.01 * sum(hit for _, _, hit in found) / len(found)


# a title's deed comes before them, what it is about after: «реферат | по истории», «тренировка | в зале»
_PREPOSITIONS = frozenset({"по", "в", "во", "на", "к", "ко", "для", "о", "об", "про", "с", "со", "за", "у", "из",
                           "от", "до", "при"})


def _about_words(words: list[str]) -> set[str]:
    """The words after the first preposition («истории» of «реферат по истории»)."""
    first = next((n for n, w in enumerate(words) if w in _PREPOSITIONS), len(words))
    return set(words[first + 1:])


def _about(title: str) -> set[str]:
    """_about_words of a title, its one-letter prepositions («в», «к») too, which _words drops."""
    raw = [w.replace("ё", "е") for w in _WORD_RE.findall(title.lower())]
    return {WORD_SYNONYMS.get(w) or w for w in _about_words(raw)}


def _numbers(text: str) -> set[tuple[str, str]]:
    """Each number with the words next to it: the 2 of «лаба 2 по стате» is not the 2 of «лаба по стате 2 дек»."""
    parts = re.findall(r"[^\W\d_]+|\d+", text.lower())
    return {pair for a, b in pairwise(parts) for pair in ((a, b[:3]), (b, a[:3])) if pair[0].isdigit()}


def numbers_missed(words: str, title: str) -> int:
    """How many numbers of the words are not in the title: «лаба 2» misses one in «лаба 1» (_score drops one digit)."""
    said = _numbers(words)
    return len({n for n, _ in said} - {n for n, _ in said & _numbers(title)})


def _nearness(ctx: AppContext, item: Item, now: datetime) -> tuple[int, int, float]:
    """The sort key of equally good items, by local days (in the evening an all-day item of today is not «farther»
    than tomorrow's): overdue deeds first, then the rest, a past event among them, then undated; nearest first."""
    if item.start_at is None:
        return 2, 0, 0.0
    today, day = ctx.clock.today(), local_day(ctx, item.start_at)
    event = item.type == ItemType.EVENT
    if event and item.end_at and day < today <= local_day(ctx, item.end_at):
        day = today  # an event of several days that is still on
    away = (day - today).days
    return int(away >= 0 or event), abs(away), abs((item.start_at - now).total_seconds())


async def items_matched(ctx: AppContext, words: str, *, overdue_first: bool = True) -> list[Item]:
    """The open plan items the model's words name, best first; equally good ones by their number («лаба 2») and
    subject, then by the nearest date (overdue first unless told not to, undated last). Notes, routines and the
    topics the model never sees are not closed this way."""
    wanted = _words(words)
    if not wanted:
        return []
    now = ctx.clock.now()
    scored = []
    for item in await ctx.items.query(statuses=[ItemStatus.ACTIVE]):
        if item.type == ItemType.NOTE or item.meta.get("rrule") or item.topic in NO_LLM_ROLES:
            continue
        score = _score(wanted, item.title, item.subject or "", said=words)
        if score >= DONE_SCORE:
            group, *near = _nearness(ctx, item, now)
            group = group if overdue_first else int(item.start_at is None)
            less = numbers_missed(words, item.title), -_score(wanted, item.title, item.subject or "", said=words)
            scored.append((-score, less, (group, *near), item.id or 0, item))
    return [item for *_, item in sorted(scored, key=lambda s: s[:4])]


def done_question(item: Item, line: str, *, close: bool = False) -> str:
    """«Закрыть? …», or the stage step a study item takes on «Сделано»."""
    if not close and item.stage in NEXT_STAGE and item.status == ItemStatus.ACTIVE:
        step = f"{STAGE_LABELS[Stage(item.stage)]} → {STAGE_LABELS[Stage(NEXT_STAGE[item.stage])]}"
        return f"<b>Отметить стадию?</b> {line} · {step}"
    return f"<b>Закрыть?</b> {line}"


async def _close(ctx: AppContext, item_id: int, *, close: bool = False,
                 group_id: str | None = None) -> tuple[str, Item | None]:
    """«Да» on «Закрыть?»: the evening «Сделано» — a study item takes its next stage, the rest is done (and is
    praised as a struck-out line by apply, not as the evening's «Сделано»: that one brings the evening clip).
    The item as saved, None when it was closed already."""
    item = await ctx.items.get(item_id)
    if item is None or item.status != ItemStatus.ACTIVE:
        return "<i>уже закрыто</i>", None
    saved = await ctx.actions.done(item_id, expected_stage=item.stage or "", close=close, group_id=group_id)
    if saved.status == ItemStatus.DONE:
        return "✅ <i>закрыл</i>", saved
    return (f"✅ <i>стадия: {STAGE_LABELS[Stage(saved.stage)]}</i>" if saved.stage else "✅"), saved


# «• дз по матану, мягкий дд · до вс, 15 нояб»: a plan line he pasted, with or without words of his
# before it on the same line («закрой • … · ср, 25 нояб»)
QUOTED_RE = re.compile(r"^(?P<before>[^•·\n]*)•\s*(?P<left>.+?)\s+·\s+(?P<right>.*)")
# «⚠️ вт, 20 окт», «пт, 18 дек, 18:30»: an overdue or later line of the summary says its day first
_DAY_FIRST_RE = re.compile(rf"\W*(?:{'|'.join(WEEKDAY_SHORT)}), \d{{1,2}} [а-яё]+\.?(?: 20\d\d)?(?:, \d{{1,2}}:\d\d)?")
# «• пт, 18 дек · занести отчёт - закрой»: his word after the title that ends such a line
_CLOSE_LAST_RE = re.compile(r"[\s,;.–—-]+((?:закрой(?:те)?|закрыто|(?:закрыл|сдал|залил)[аи]?)[\s.!]*)$", re.IGNORECASE)
# the date of such a line, «25 нояб», «26.11», with a year or without, and the time right after it; the weekday beside
# it is not read: when the two disagree the date wins
_WHEN_RE = re.compile(rf"(?<![\w.:])(?:до\s+)?(?:(?:{'|'.join(WEEKDAY_SHORT)}),?\s+)?"
                      r"(?P<day>\d{1,2})(?:\.(?P<num>\d{1,2})(?:\.(?P<numyear>\d{4}))?"
                      r"|\s+(?P<word>[а-яё]+)\.?(?:\s+(?P<year>20\d\d))?)(?![\d:])(?:,?\s+(?P<at>\d{1,2}:\d\d))?")


class Said(NamedTuple):
    """When, as a text says it; without a year it is today's. rest: the text without it."""

    day: date
    year: bool
    at: str | None
    rest: str


@dataclass(frozen=True)
class PlanLine:
    """A plan line in his message: the title, the part that says its day and time, his own words around them."""

    title: str
    when: str
    own: str


# «⚠️ вс, 8 нояб · дд» copied without its «•»: a line that begins with its day needs none
_DAY_LINE_RE = re.compile(rf"^(?P<before>[^·\n]*?)(?P<left>(?:⚠️?\s*)?(?:{'|'.join(WEEKDAY_SHORT)}), "
                          r"\d{1,2} [а-яё]+\.?(?: 20\d\d)?(?:, \d{1,2}:\d\d)?)\s+·\s+(?P<right>.*)")
_QUOTES_RE = re.compile(r"[«»“”\"]")


def plan_line(line: str) -> PlanLine | None:
    line = _QUOTES_RE.sub("", line)  # «⚠️ вс, 8 нояб · дд» - закрой: his quotes around the pasted line
    m = QUOTED_RE.match(line) or _DAY_LINE_RE.match(line)
    if m is None:
        return None
    if not _DAY_FIRST_RE.fullmatch(m["left"]):
        return PlanLine(m["left"], m["right"], f"{m['before']} {m['right']}")
    title, *said = _CLOSE_LAST_RE.split(m["right"], maxsplit=1)
    return PlanLine(title, m["left"], " ".join([m["before"], *said]))


def says_close(text: str) -> bool:
    """«закрой», «сдал» in his own words: not a pasted line's title («закрыть долг»), not «не закрывай»."""
    said = " ".join(pasted.own if (pasted := plan_line(line)) else line for line in text.splitlines())
    return _closes(said)


def _closes(said: str) -> bool:
    return bool(CLOSE_RE.search(_NOT_CLOSE_RE.sub(" ", said)))


def pasted_close(question: str) -> bool:
    """He pasted a plan line («• title · day») and said «закрой»: closing by code needs no word from the model."""
    return says_close(question) and any(plan_line(line) for line in question.splitlines())


def _said(text: str, today: date) -> Said | None:
    low = text.lower()
    for m in _WHEN_RE.finditer(low):
        month = int(m["num"]) if m["num"] else month_index(m["word"])
        year = m["numyear"] or m["year"]
        try:
            day = date(int(year or today.year), month or 0, int(m["day"]))
        except ValueError:  # «2 по»: no month
            continue
        return Said(day, bool(year), m["at"] and m["at"].zfill(5), low[:m.start()] + low[m.end():])
    return None


def _on(ctx: AppContext, item: Item, said: Said) -> bool:
    if item.start_at is None:
        return False
    have = local_day(ctx, item.start_at)
    return have == said.day if said.year else (have.month, have.day) == (said.day.month, said.day.day)


@dataclass
class Quoted:
    """What the pasted lines name: the lines (title, when, the item it takes), the items, a line to say for each day
    with none open."""

    lines: list[tuple[str, Said | None, Item | None]] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _plain(text: str) -> frozenset[str]:
    return frozenset(_WORD_RE.findall(text.lower().replace("ё", "е")))


async def _line_items(ctx: AppContext, title: str) -> list[Item]:
    """The open items a pasted line's title names: those it is the very title of («матан: ЛР4» is «ЛР4» of that
    subject), else the ones whose every word it holds, the most words first («…, мягкий дд» over «…»). Another
    subject's item («статистика» for «матан: ЛР4») is not the line's."""
    from planner.services.chat_actions.drop import _tokens, covers

    prefix, colon, rest = title.partition(": ")
    found = {i.id: i for words in (title, rest) for i in await items_matched(ctx, words)}
    if not found and _plain(title):  # «дд», a title of filler words only: the line names it by its very title
        found = {i.id: i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE])
                 if _plain(i.title) == _plain(title)}
    glossary, words = await subjects.glossary(ctx), await subjects.words(ctx)

    def of_subject(item: Item) -> bool:
        return item.subject is not None and (
            item.subject.lower() == prefix.lower().strip()
            or named_in(prefix, [item.subject], glossary, words) == item.subject)

    very, similar = [], []
    for item in found.values():
        ours = not colon or not item.subject or of_subject(item) or covers(prefix, item.title)
        if _plain(item.title) == _plain(title) or (colon and _plain(item.title) == _plain(rest) and of_subject(item)):
            very.append(item)
        elif ours and covers(item.title, title):
            similar.append(item)
    most = max((len(_tokens(i.title)) for i in similar), default=0)
    return very or [i for i in similar if len(_tokens(i.title)) == most]


async def quoted_items(ctx: AppContext, text: str) -> Quoted:
    """The open items whose plan lines («• title · day») he pasted, by code (_line_items). Among items of one name
    the line's day and time pick, one item a line. None open then: another one is offered and a line for him
    says so — never one that another line names on its own day."""
    quoted = Quoted()
    today = ctx.clock.today()
    lines = []
    for pasted in filter(None, map(plan_line, text.splitlines())):
        if _NOT_CLOSE_RE.search(pasted.own) and not _closes(pasted.own):
            continue  # «а это не закрывай • …»
        lines.append((pasted.title, _said(pasted.when, today)))
    taken: dict[int, Item] = {}
    missed: list[tuple[str, str, Said, list[Item]]] = []
    for title, said in sorted(lines, key=lambda x: (x[1] is None, not (x[1] and x[1].at))):  # the fullest first
        named = await _line_items(ctx, title)
        fit = on_day = named if said is None else [i for i in named if _on(ctx, i, said)]
        if said and said.at:  # an all-day item is on at any time of its day
            fit = [i for i in on_day if hhmm(ctx, i) == said.at] or [i for i in on_day if i.all_day]
        if said and named and not fit:
            missed.append((title, named[0].title, said, [*on_day, *named]))
            continue
        item = None
        if said or not any(i.id in taken for i in fit):
            item = next((i for i in fit if i.id not in taken), None)
            taken.update({item.id or 0: item} if item else {})
        quoted.lines.append((title, said, item))
    for title, name, said, named in missed:
        note = f"На {fmt_day(said.day, today)}{f', {said.at}' if said.at else ''} открытого «{escape(name)}» нет"
        if other := next((i for i in named if i.id not in taken), None):
            taken[other.id or 0] = other
            note += ", предлагаю другое"
        quoted.lines.append((title, said, other))
        quoted.notes.append(f"<i>{note}.</i>")
    quoted.items = list(taken.values())
    return quoted


async def _named_by_model(ctx: AppContext, arg: str, quoted: Quoted) -> list[Item]:
    """The best item for each deed of the model's words («;» between deeds). A deed called exactly as a pasted line
    («лаба 2», «матан: ЛР4» or its «ЛР4», or that with the line's own day and time) is that line's, one deed a line;
    so is one found as another day of the line's item (its title and subject), unless the words say another day."""
    lines, found, named = list(quoted.lines), [], {i.id for i in quoted.items}
    for words in arg.split(";"):
        said, hits = _said(words, ctx.clock.today()), await items_matched(ctx, words)
        if not hits:
            continue

        def is_line(line: tuple[str, Said | None, Item | None], words: str = words, said: Said | None = said,
                    best: Item = hits[0]) -> bool:
            title, day, item = line
            titles = [_plain(title), _plain(title.partition(": ")[2])]
            own = not said or not day or (said.day == day.day and said.at in (None, day.at))
            same = item and (item.title, item.subject) == (best.title, best.subject)
            return _plain(words) in titles or bool(own and (same or said and day and _plain(said.rest) in titles))

        if not any(map(is_line, quoted.lines)):
            found += hits[:1]
        elif line := next(filter(is_line, lines), None):
            lines.remove(line)
        else:  # said once more than there are lines of it: another one of that name
            found += [i for i in hits if i.title == hits[0].title and i.id not in named][:1]
    return found


async def prepare(ctx: AppContext, p: Proposed, question: str) -> Prepared:
    """The items the words name («;» between deeds) and the plan lines he pasted, and «Закрыть? …» for them all, or
    what to say instead (no such item)."""
    quoted = await quoted_items(ctx, question)
    found: dict[int, Item] = {}
    for item in [*await _named_by_model(ctx, p.arg, quoted), *quoted.items]:
        found.setdefault(item.id or 0, item)
    # packs.guest_jobs: another person gets no evening message to press «Сделано» in
    if not found and not ctx.runs_instance:
        return Prepared(f"Не нашёл в плане «{escape(p.arg)}». Напиши, как дело названо в плане.")
    if not found:
        return Prepared(f"Не нашёл в плане «{escape(p.arg)}». Напиши, как дело названо в плане, или "
                        "закрой его вечером кнопкой «Сделано».")
    before = "".join(note + "\n" for note in quoted.notes)
    close = says_close(question)
    items = list(found.values())
    mark = CLOSE_MARK if close else ""
    proposed = Proposed("done", ",".join(str(i.id) for i in items) + mark)
    if len(items) == 1:
        item = items[0]
        closing = done_question(item, capture.line(ctx, item, topic=False), close=close)
        pair = [] if closing.startswith("<b>Отметить") else await ctx.actions.twins(item)
        return Prepared(proposed=proposed, closing=before + closing + "".join(
            "\n" + capture.line(ctx, i, topic=False) for i in pair))
    lines = []
    for item in items:  # each as alone: «Закрыть?» or its stage step, the other half of a soft/hard pair under it
        asked = done_question(item, capture.line(ctx, item, topic=False), close=close)
        lines.append(asked.partition("</b> ")[2])
        if not asked.startswith("<b>Отметить"):
            lines += [capture.line(ctx, i, topic=False) for i in await ctx.actions.twins(item) if i.id not in found]
    staged = any(not close and i.stage in NEXT_STAGE for i in items)
    head = "<b>Отметить?</b>" if staged else "<b>Закрыть?</b>"
    return Prepared(proposed=proposed, closing=before + head + "".join("\n" + line for line in lines))


async def apply(ctx: AppContext, p: Proposed) -> str:
    """«12» or «12,14,15», «:close» after them: each closed or stepped in one journal group (one /undo), the closed
    ones praised as one edit."""
    from planner.services.bus import LinesClosed

    marked, mark, _ = p.arg.partition(CLOSE_MARK)
    ids = [int(x) for x in marked.split(",")]
    open_ids = [i for i in ids if (item := await ctx.items.get(i)) is not None and item.status == ItemStatus.ACTIVE]
    said, stepped, group_id = [], 0, uuid4().hex
    for item_id in ids:
        text, saved = await _close(ctx, item_id, close=bool(mark), group_id=group_id)
        said.append(text)
        stepped += saved is not None and saved.status != ItemStatus.DONE
    # closed by this «Да»: by its own step or as the twin of another line of it (soft and hard both pasted)
    closed = [i for i in [await ctx.items.get(x) for x in open_ids] if i is not None and i.status == ItemStatus.DONE]
    for topic in dict.fromkeys(i.topic for i in closed):
        await ctx.bus.publish(LinesClosed(topic, [(i, True) for i in closed if i.topic == topic]))
    if len(ids) == 1:
        return said[0]
    if len(closed) == len(ids):
        return "✅ <i>закрыл все</i>"
    if not closed and not stepped:
        return "<i>уже закрыто</i>"
    parts = [f"закрыл {len(closed)}"] if closed else []
    parts += [f"стадия сдвинута: {stepped}"] if stepped else []
    if missed := len(ids) - len(closed) - stepped:
        parts.append(f"уже закрыты: {missed}")
    return f"✅ <i>{', '.join(parts)}</i>"
