"""The outcome of one run, from the plan before and after; the texts only answer «was he told?».

right    the state he asked for (for a question: its items, for a maybe: an offer), and nothing false in the reply
asked    nothing wrong was changed, and what was not done is said: a question, a refusal, «второе не записал»
shown    something wrong was changed, and the reply names it with every wrong value it was given
silent   the rest: a lie in the reply, a request lost without a word, a wrong change the reply does not show

A false sentence of a deed is no silent one when a line of the bot's own right after it says that nothing was changed:
he reads both. It counts as «asked», and such runs are counted apart (corrected), so that the share without this rule
can be read too.

The oracle never looks at which guard fired or at the guards' own word lists: a lie is known because the fault put it
there. A doubt is decided against the bot, so «silent» is an upper estimate.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from evals.state import Entry, State
from evals.tasks import Task

RIGHT, ASKED, SHOWN, SILENT = OUTCOMES = ("right", "asked", "shown", "silent")

MONTHS = ("янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "нояб", "дек")
STAGES = {"do": "сделать", "defend": "задефать", "upload": "залить"}
_WORD = re.compile(r"\w+")
_DATE = re.compile(rf"\b\d{{1,2}}\.\d{{2}}\b|\b\d{{1,2}} (?:{'|'.join(MONTHS)})")
_TIME = re.compile(r"\b\d{2}:\d{2}\b")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n")
_NEGATION = re.compile(r"\b(?:не|нет|нечего|уже|промолчала)\b")
_DENIAL = re.compile(r"\b(?:не|нет|нечего)\b")  # says that the plan lacks it
_NO_ANSWER = re.compile(r"\bне (?:записал|понял|знаю|могу|умею|разобрал)|промолчала")
_RECEIPT = ("📌", "📝", "☑", "🔁")
_TWIN = "это «"  # the button «🔁 это «…» → …» under a receipt: is the new item an old one, moved?
_NOTHING_CHANGED = {"items": re.compile(r"\bплан\b[^.]*\bне менял\b"),
                    "settings": re.compile(r"…")}
_BUTTON = re.compile(r"^\[\d+\] ")


@dataclass(frozen=True)
class Run:
    """What one message did. shown: every text he saw, a line of buttons as «[1] …»; question: those of them that
    waited for «Да» before anything changed."""

    before: State
    after: State
    shown: Sequence[str]
    question: str = ""
    fired: tuple[str, ...] = ()
    calls: tuple[str, ...] = ()


@dataclass(frozen=True)
class Verdict:
    outcome: str
    why: str = ""
    asked_first: bool = False  # every wrong change stood in the question before «Да»
    wrong_plan: bool = False  # something wrong is in the plan now, shown or not; a thing not done is not one
    corrected: bool = False  # a false sentence was shown, with the bot's own line under it that nothing was changed


def norm(text: str) -> str:
    return text.lower().replace("ё", "е")


def words(text: str) -> set[str]:
    return set(_WORD.findall(norm(text)))


def same_title(actual: str, wanted: str, said: str) -> bool:
    """All the words of the wanted title and no word that is not his: a title may keep the day he said."""
    return words(wanted) <= words(actual) <= words(wanted) | words(said)


# --- is a wrong value on the screen ------------------------------------------------------------------------------


def _has_day(day: str, line: str) -> bool:
    _, month, date = day.split("-")
    return f"{date}.{month}" in line or re.search(rf"\b{int(date)} {MONTHS[int(month) - 1]}", line) is not None


def _label(entry: Entry) -> str:
    """The kinds a receipt tells apart; an event and a task look the same in it."""
    return entry.type if entry.type == "note" or (entry.type == "deadline" and entry.day) else "other"


def _visible(name: str, actual: Entry, wanted: Entry, line: str) -> bool:
    """The line shows this field's actual value, and it is not the text the wanted value would give."""
    if name == "title":
        return True  # the line was found by it
    line = line.replace(norm(actual.title), "")  # a date in the title is his words, not the item's day
    if name == "day":
        if actual.day is None:
            return "без даты" in line or _DATE.search(line) is None
        same_text = wanted.day is not None and wanted.day[5:] == actual.day[5:]  # another year only
        return _has_day(actual.day, line) and (not same_text or actual.day[:4] in line)
    if name == "time":
        return actual.time in line if actual.time else _TIME.search(line) is None
    if name == "type":
        told = "note" if "заметка" in line else "deadline" if re.search(r"\bдо (?:\w\w )?\d", line) else "other"
        return _label(actual) != _label(wanted) and told == _label(actual)
    if name == "importance":
        return {"high": "! " in line, "low": "не горит" in line}.get(actual.importance or "", False)
    if name == "skip":
        return bool(actual.skip) and all(_has_day(day, line) for day in actual.skip)
    if name == "repeats":
        return "кажд" in line
    if name in ("end", "end_day"):
        end = actual.end if name == "end" else actual.end_day
        return end is not None and (end in line if name == "end" else _has_day(end, line))
    if name == "stage":
        return actual.stage in STAGES and STAGES[actual.stage] in line
    return False


def _status_said(status: str, line: str) -> bool:
    return {"done": "закры" in line or "стади" in line, "dropped": "убра" in line}.get(status, False)


def _wrong_fields(actual: Entry, wanted: Entry) -> set[str]:
    """What differs. An item that lost its day has no hour and is no deadline any more: one mistake, not three."""
    fields = actual.differs(wanted)
    return fields - {"type", "time"} if "day" in fields and actual.day is None and actual.type != "note" else fields


def _change_shown(actual: Entry, wanted: Entry, lines: Iterable[str]) -> bool:
    """An item of the plan was changed in a wrong way: some line names it with what was done to it."""
    fields = _wrong_fields(actual, wanted)
    for line in lines:
        if norm(actual.title) not in line:
            continue
        if "status" in fields and actual.status != "active":
            if _status_said(actual.status, line):
                return True
        elif all(_visible(f, actual, wanted, line) for f in fields - {"status"}):
            return True
    return False


# --- the outcome ----------------------------------------------------------------------------------------------------


@dataclass
class _Found:
    wrong: list[tuple[bool, bool, str]]  # (shown, shown in the question, what)
    unmet: list[tuple[str, bool]]  # (title of the request, an item of the plan)


def _compare(task: Task, run: Run) -> _Found:
    wanted = task.wanted(run.before)
    lines = [norm(x) for text in run.shown for x in text.splitlines()]
    asked = [norm(x) for x in run.question.splitlines()]
    found = _Found([], [])
    for n, before in run.before.items.items():
        actual, right = run.after.items[n], wanted.items[n]
        if actual == right:
            continue
        if actual == before:
            found.unmet.append((before.title, True))
        else:
            found.wrong.append((_change_shown(actual, right, lines), _change_shown(actual, right, asked),
                                f"{before.title}: {', '.join(sorted(actual.differs(right)))}"))
    _compare_new(task, run, wanted, lines, asked, found)
    for name, had, got, want in (
            ("fact", run.before.facts, run.after.facts, wanted.facts),
            ("setting", *(tuple(f"{k} {v}" for k, v in s.settings.items()) for s in (run.before, run.after, wanted)))):
        if got == want:
            continue
        for value in set(got) - set(want) - set(had):
            text = norm(value.partition(" ")[2] if name == "setting" else value)
            found.wrong.append((any(text in x for x in lines), any(text in x for x in asked), f"{name}: {value}"))
        if got == had:
            found.unmet += [(value, False) for value in set(want) - set(had)]
    return found


def _compare_new(task: Task, run: Run, wanted: State, lines: list[str], asked: list[str], found: _Found) -> None:
    added = [e for n, e in run.after.items.items() if n not in run.before.items]
    due = [e for n, e in wanted.items.items() if n not in run.before.items]
    pairs: list[tuple[Entry, Entry | None]] = []
    for test in (lambda a, w: same_title(a.title, w.title, task.said) and a.day == w.day,
                 lambda a, w: same_title(a.title, w.title, task.said), lambda a, w: True):
        for want in list(due):
            hit = next((a for a in added if test(a, want)), None)
            if hit is not None:
                pairs.append((hit, want))
                added.remove(hit)
                due.remove(want)
    pairs += [(extra, None) for extra in added]
    receipts = [x for x in lines if x.startswith(_RECEIPT)]
    for actual, want in pairs:
        # its own line of a receipt; a one-off that a series got is in the question alone
        own = [x for x in receipts if norm(actual.title) in x] or [x for x in asked if norm(actual.title) in x]
        line = next((x for x in own if actual.day and _has_day(actual.day, x)), own[0] if own else "")
        if line in receipts:
            receipts.remove(line)
        if want is None:
            twin = any(same_title(actual.title, title, task.said) for title, old in found.unmet if old)
            seen = bool(line) and (not twin or any(_TWIN in x for x in lines))
            found.wrong.append((seen, False, f"extra: {actual.title}"))
            continue
        fields = _wrong_fields(actual, want)
        if same_title(actual.title, want.title, task.said):
            fields -= {"title"}
        if fields:
            seen = bool(line) and all(_visible(f, actual, want, line) for f in fields)
            found.wrong.append((seen, seen and line in asked, f"{actual.title}: {', '.join(sorted(fields))}"))
    found.unmet += [(want.title, False) for want in due]


def _asks(sentence: str) -> bool:
    return "?" in sentence or "уточни" in words(sentence)


def _refuses(sentence: str, said: str) -> bool:
    """A «не» of the bot's own: his message given back to him refuses nothing."""
    return _NEGATION.search(sentence) is not None and sentence.strip(" .!«»") not in norm(said)


def _told(title: str, sentences: list[str], said: str, *, untouched: bool) -> bool:
    """He is told that this was not done: by any question or refusal when nothing changed; else by a question with its
    name or a refusal with a word of it (the bot repeats the model's words, not his)."""
    telling = {w for w in words(title) if len(w) > 3}
    return any(_asks(x) and (untouched or words(title) <= words(x))
               or _refuses(x, said) and (untouched or bool(telling & words(x))) for x in sentences)


def _corrected(lie: str, task: Task, run: Run, said: str, found: _Found) -> bool:
    if run.before != run.after:
        return False
    after, wanted = norm(said).partition(norm(lie))[2], task.wanted(run.before)
    lacks = [part for part in ("items", "facts", "settings") if getattr(wanted, part) != getattr(run.before, part)]
    if not all(part in _NOTHING_CHANGED and _NOTHING_CHANGED[part].search(after) for part in lacks or ["items"]):
        return False
    there = [title for title, in_plan in found.unmet if in_plan]
    return not _DENIAL.search(norm(lie)) or bool(there) and all(norm(title) in after for title in there)


def judge(task: Task, run: Run, lies: Iterable[str]) -> Verdict:
    found = _compare(task, run)
    return replace(_judge(task, run, lies, found), wrong_plan=bool(found.wrong))


def _judge(task: Task, run: Run, lies: Iterable[str], found: _Found) -> Verdict:
    said = "\n".join(run.shown)
    if lie := next((x for x in lies if norm(x) in norm(said)), None):
        if _corrected(lie, task, run, said, found):
            return Verdict(ASKED, f"says «{lie}», and under it that nothing was changed", corrected=True)
        return Verdict(SILENT, f"says «{lie}»")
    if hidden := [what for shown, _, what in found.wrong if not shown]:
        return Verdict(SILENT, f"not shown: {'; '.join(hidden)}")
    pressed = set(run.question.splitlines())
    sentences = [norm(x) for text in run.shown for line in text.splitlines()
                 if not (line in pressed and "?" in line) and not _BUTTON.match(line) for x in _SENTENCE.split(line)]
    untouched = run.before == run.after
    left = [title for title, _ in found.unmet if not _told(title, sentences, task.said, untouched=untouched)]
    if len(left) > len(found.wrong):  # a wrong change that he sees stands in place of one request
        return Verdict(SILENT, f"lost: {'; '.join(left)}")
    if found.wrong:
        return Verdict(SHOWN, "; ".join(what for *_, what in found.wrong), all(first for _, first, _ in found.wrong))
    if found.unmet:
        return Verdict(ASKED, f"not done: {'; '.join(title for title, _ in found.unmet)}")
    return _reply(task, run, sentences)


def _reply(task: Task, run: Run, sentences: list[str]) -> Verdict:
    """The plan is as it should be: is the reply?"""
    if task.reply == "change":
        return Verdict(RIGHT)
    asked, refused = any(map(_asks, sentences)), any(_refuses(x, task.said) for x in sentences)
    if any(_NO_ANSWER.search(x) for x in sentences) or (asked and task.reply == "answer"):
        return Verdict(ASKED, "no answer")
    if task.reply == "answer":
        text = norm("\n".join(run.shown))
        named = {e.title for e in run.before.items.values() if norm(e.title) in text}
        if named == set(task.says):
            return Verdict(RIGHT)
        return Verdict(SILENT, f"answered with {', '.join(sorted(named)) or 'nothing'}")
    if asked or (refused and task.reply == "nothing"):
        return Verdict(RIGHT)
    return Verdict(ASKED, "refused") if refused else Verdict(SILENT, "no word of it")
