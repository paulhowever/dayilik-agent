"""Which of his subjects a text is about, by code: a subject is named when every
word of its name is in the text (a glossary short form read out), or when the text has words only that subject's
list has («UMLAUT», «ABLAUT» → «Общее языкознание»). Exactly one subject or None: never a guess between two."""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import NamedTuple

_WORD_RE = re.compile(r"[\wё]+")
# Kinds of work, not subjects: every subject has a «дз» and a «лаба»; the model's list must not tell by them
GENERIC = frozenset({"дз", "домашка", "домашнее", "задание", "лаба", "лабораторная", "лекция", "практика", "кр",
                     "контрольная", "экзамен", "зачет", "курсовая", "проект", "отчет", "сдать", "дедлайн", "тест",
                     # common English words the model gave for whole fields: they tell no subject
                     "data", "learning", "model", "models", "system", "systems", "analysis", "method", "theory",
                     "rate", "state", "space", "quality", "form", "group", "plot", "unit", "root", "review"})
# Russian endings of three letters («процессами», «общего»); a longer rest is another word, not a form
ENDINGS = frozenset({"ами", "ями", "ого", "его", "ому", "ему", "ыми", "ими", "ией", "иям", "иях", "ием"})
MAX_WORDS = 30  # a subject's list
WORD_CHARS = 30
# Russian letters in Latin as a name is written in Telegram (Фёдор Щукин → Fyodor Shchukin); variants meet in _key
LATIN = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя", ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l",
                                                      "m", "n", "o", "p", "r", "s", "t", "u", "f", "h", "ts", "ch",
                                                      "sh", "shch", "", "y", "", "e", "yu", "ya"], strict=True))
SURNAME = 4  # letters a surname needs to be looked for: «Ли» would be in every other word
CANDIDATES = 3  # subjects a question offers


def words_of(text: str) -> list[str]:
    return [w.replace("ё", "е") for w in _WORD_RE.findall(text.lower()) if len(w) >= 2]


def same_word(a: str, b: str) -> bool:
    """One word in two forms («обучению», «обучение», «рядами», «рядов»): one stem of 3+ letters, and what is left of
    each word is an ending — up to two letters, or one of the three-letter endings. Short words («svo», «ipa») only as
    they are. Not «стата» and «стационарность», «теорию» and «теорема»."""
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    stem = len(os.path.commonprefix([a, b]))
    return stem >= 3 and all(len(w) - stem <= 2 or w[stem:] in ENDINGS for w in (a, b))


def clean(words: Sequence[object]) -> list[str]:
    """The model's words for a subject: lower case, no kinds of work, each once. A phrase is dropped whole: its
    words apart («learning», «rate») say nothing; «IPA/SVO» is two words."""
    out: list[str] = []
    for raw in words:
        if len(str(raw).split()) > 1:
            continue
        for w in words_of(str(raw)[:WORD_CHARS]):
            if w not in GENERIC and w not in out:
                out.append(w)
    return out[:MAX_WORDS]


def read_out(said: Sequence[str], glossary: Mapping[str, str]) -> list[str]:
    """What the abbreviations among the words stand for, in a form with a stem of 4+ letters («по системке», «стату»;
    not «рядом» for «рядам»); a short of two words («вч гем») by two words in a row («вч гему»)."""
    pairs = [f"{a} {b}" for a, b in zip(said, said[1:], strict=False)]

    def says(w: str, short: str) -> bool:
        return w == short or (len(os.path.commonprefix([w, short])) >= 4 and same_word(w, short))

    return [full for short, full in glossary.items()
            if any(says(w, short.replace("ё", "е")) for w in (pairs if " " in short else said))]


def named_in(text: str, subjects: Sequence[str], glossary: Mapping[str, str],
             words: Mapping[str, Sequence[str]] | None = None) -> str | None:
    """The one subject the text names (its whole name, else words only its list has), or None."""
    said = words_of(text)
    said += [w for full in read_out(said, glossary) for w in words_of(full)]

    def has(w: str) -> bool:
        return any(same_word(w, x) for x in said)

    by_name = [s for s in subjects if (name := words_of(s)) and all(has(w) for w in name)]
    if by_name:
        return by_name[0] if len(by_name) == 1 else None
    lists = {s: set(words.get(s) or []) for s in subjects} if words else {}
    shared = Counter(w for ws in lists.values() for w in ws)
    by_words = [s for s, ws in lists.items() if any(shared[w] == 1 and has(w) for w in ws)]
    return by_words[0] if len(by_words) == 1 else None


def canonical(subject: str, subjects: Sequence[str], words: Mapping[str, Sequence[str]]) -> str | None:
    """The model's subject as one of his: the same name in any case, or the one it names; None when it is none."""
    low = " ".join(subject.lower().split())
    exact = [s for s in subjects if s.lower() == low]
    return exact[0] if exact else named_in(subject, subjects, {}, words)


def _key(latin: str) -> str:
    """One spelling of a name in Latin: kh/h, yo/e, ye/e, iu/yu, ia/ya, j/y."""
    for a, b in (("kh", "h"), ("yo", "e"), ("ye", "e"), ("jo", "e"), ("iu", "yu"), ("ia", "ya"), ("j", "y")):
        latin = latin.replace(a, b)
    return latin


def translit(text: str) -> str:
    return "".join(LATIN.get(c, c) for c in text.lower())


def _surname_in(surname: str, said: Sequence[str]) -> bool:
    """The surname or its case form («Щукина», «Щукиным»), in Russian or in Latin («Shchukin»)."""
    latin = _key(translit(surname))
    return any(w.startswith(surname) and len(w) - len(surname) <= 3
               or _key(w).startswith(latin) and len(_key(w)) - len(latin) <= 2 for w in said)


def by_teacher(text: str, teachers: Mapping[str, Sequence[str]]) -> list[str]:
    """The subjects of the teachers the text names by surname (my.itmo writes «Фамилия Имя Отчество»), sorted."""
    said = words_of(text)
    found = {s for name, taught in teachers.items()
             if len(surname := (words_of(name) or [""])[0]) >= SURNAME and _surname_in(surname, said) for s in taught}
    return sorted(found, key=str.lower)


class Guess(NamedTuple):
    subject: str | None  # his subject, when the code can tell
    candidates: list[str]  # else the ones to offer, most likely first (at most CANDIDATES)


def sender_key(origin: str) -> str:
    return " ".join(origin.lower().replace("ё", "е").split())


def resolve(text: str, subjects: Sequence[str], glossary: Mapping[str, str], words: Mapping[str, Sequence[str]],
            *, teachers: Mapping[str, Sequence[str]], senders: Mapping[str, str], origin: str | None,
            day: Sequence[str]) -> Guess:
    """By code: his name or abbreviation of the subject in the text; else its teacher,
    the one who sent it (a forward's origin) or one named in the text; else a sender he named the subject of before;
    else words only one subject has. A teacher of two subjects and the subjects with a class on the day the text
    names (`day`) are only offered: that day may have no class of the subject the text is about."""
    if named := named_in(text, subjects, glossary):
        return Guess(named, [])
    taught = [s for s in by_teacher(f"{origin or ''} {text}", teachers) if s in subjects]
    if len(taught) == 1:
        return Guess(taught[0], [])
    if origin and (known := senders.get(sender_key(origin))) in subjects:
        return Guess(known, [])
    if named := named_in(text, subjects, glossary, words):
        return Guess(named, [])
    offered = list(dict.fromkeys(s for s in [*taught, *day] if s in subjects))
    return Guess(None, offered[:CANDIDATES])


def prompt_part(words: Mapping[str, Sequence[str]]) -> str:
    lines = [f"- {name}: {', '.join(ws)}" if ws else f"- {name}" for name, ws in words.items()]
    return "\n".join(["Предметы семестра (subject — только одно из этих названий, как написано, или null; после "
                      "двоеточия — слова, по которым предмет узнать):", *lines,
                      # «дз по матану + статистика»: a deed per subject, not one null
                      "Сегмент про дела двух предметов — два пункта, у каждого свой subject."])
