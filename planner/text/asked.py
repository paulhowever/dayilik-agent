"""A guest's message while the model is out (his limit, the provider down): a question or plain chatter, which is
answered with the limit line, or a deed, which is kept as is (services/assistant.reply).

By code and narrow on purpose: a deed lost as «a question» is worse than a question kept as a stray deed (that one has
«Не то» under its receipt). A question ends with «?» or starts with a question word that is a whole word («что-то
купить», «как-нибудь потом» are deeds), is no fixed phrase («как минимум», «как обычно», «чем раньше»), opens no
clause before the deed («когда приду домой, купить молоко», «когда буду в центре забрать посылку»), has no comma,
colon or dash after it («что купить: хлеб, молоко»), no second sentence or line («Когда экзамен. Ещё сдать отчёт до
пт», a list under «что купить») and no infinitive of a second clause («как сдать лабу узнать у старосты»: two words or
more after the question word, not right after «надо», «мне»). An infinitive of its own is still a question («где взять
методичку», «что надо сдать на неделе»): what it asks is said, and the limit line says to ask later. Chatter is a short
message of greetings, thanks and «ок» only, or of no words at all (👍).
"""

from __future__ import annotations

import re

_WORD_RE = re.compile(r"\w+(?:-\w+)*")  # «что-то», «как-нибудь» are one word: never the question word
_CLAUSE_RE = re.compile(r"[,;:]|(?:^|\s)[-–—]|[–—]")  # «… — спросить в деканате»: not the hyphen of «что-то»
LEADS = frozenset({"а", "и", "ну", "так", "слушай", "скажи", "подскажи", "бот", "эй", "кстати"})
QUESTION_WORDS = frozenset({
    "что", "чё", "че", "чо", "когда", "где", "как", "какой", "какая", "какое", "какие", "каких", "каким", "какую",
    "каком", "сколько", "почему", "зачем", "отчего", "кто", "кого", "кому", "куда", "откуда", "чем", "чего", "чей",
    "чья", "чье", "чьи",
})
# «как минимум сдать лабу», «как обычно сходить на почту»: «как» that asks nothing
AS_PHRASES = frozenset({"минимум", "максимум", "обычно", "всегда", "только", "договорились", "договаривались", "и",
                        "будто", "раньше"})
_COMPARATIVE_RE = re.compile(r"\w{2,}(?:ее|ей|ше|же)")  # «как можно скорее», «чем раньше»: no question
# «когда приду домой купить молоко»: his own «when», a deed after it
WHEN_I = frozenset({"буду", "приду", "приеду", "доеду", "выйду", "зайду", "заеду", "поеду", "пойду", "закончу",
                    "получу", "сдам", "сделаю", "увижу", "освобожусь", "вернусь", "проснусь", "доберусь"})
_REFLEXIVE_I_RE = re.compile(r"\w{3,}[ую]сь")  # «освобожусь», «соберусь»
_BREAK_RE = re.compile(r"[.!…]\s+\w|\n\s*\S")  # «Когда экзамен. Ещё …», a list on the next lines; not «18.10»
_INFINITIVE_RE = re.compile(r"\w{2,}(?:ть|ти|чь)(?:ся|сь)?")
_NOT_INFINITIVE_RE = re.compile(r"есть|опять|\w*(?:пять|шесть|девять|десять|дцать)|часть|путь|пути|ночь|дочь|мать|"
                                r"помощь|сеть|сети")
MODALS = frozenset({"надо", "нужно", "можно", "нельзя", "стоит", "осталось", "успеть", "лучше", "мне", "нам", "я",
                    "мы"})  # «что мне надо сдать»: the infinitive of the question itself
CHATTER = frozenset({
    "привет", "приветик", "приветствую", "здравствуй", "здравствуйте", "здрасте", "здрасьте", "хай", "hi", "hello",
    "hey", "добрый", "доброе", "доброго", "день", "дня", "утро", "утра", "вечер", "вечера", "ночи", "спокойной",
    "спасибо", "спасибки", "спс", "пасиб", "пасибо", "благодарю", "мерси", "thanks", "thx", "ок", "окей", "ok",
    "okay", "кк", "ага", "угу", "ясно", "понятно", "понял", "поняла", "принял", "принято", "хорошо", "отлично",
    "супер", "класс", "круто", "клево", "норм", "нормально", "ладно", "лады", "да", "нет", "неа", "пока", "ну",
    "давай", "удачи", "ого", "вау", "лол", "большое", "огромное", "тебе", "вам", "бот", "бро",
})
_LAUGH_RE = re.compile(r"[ах]{2,}|(?:хе){2,}|м{2,}|хм+")  # «ахаха», «хмм», «ммм»
CHATTER_WORDS = 6


def _words(text: str) -> list[re.Match[str]]:
    return list(_WORD_RE.finditer(text.lower().replace("ё", "е")))


def is_question(text: str) -> bool:
    """«что у меня завтра», «когда стоматолог?», «есть ли пары в пт»: a question, not a deed to keep."""
    text = text.strip()
    if text.endswith("?"):
        return True
    if _BREAK_RE.search(text):
        return False
    low = text.lower().replace("ё", "е")
    words = _words(text)
    while len(words) > 1 and words[0][0] in LEADS:  # «а что завтра», «слушай, что у меня завтра»
        words = words[1:]
    if len(words) > 1 and words[1][0] == "ли":  # «есть ли», «можно ли», «успею ли я»
        return not _CLAUSE_RE.search(low, words[1].end())
    if not words or words[0][0] not in QUESTION_WORDS:
        return False
    first, after = words[0][0], [w[0] for w in words[1:]]
    nxt = after[0] if after else ""
    if first == "как" and (nxt in AS_PHRASES or (nxt == "можно" and len(after) > 1
                                                  and _COMPARATIVE_RE.fullmatch(after[1]))):
        return False
    if first == "чем" and _COMPARATIVE_RE.fullmatch(nxt):
        return False
    if first == "когда":
        mine = after[1:] if nxt in ("я", "мы") else after
        if mine and (mine[0] in WHEN_I or _REFLEXIVE_I_RE.fullmatch(mine[0]) or mine[:2] == ["будет", "время"]):
            return False
    if any(_second_clause(after[n], after[n - 1]) for n in range(1, len(after))):
        return False
    return not _CLAUSE_RE.search(low, words[0].end())


def _second_clause(word: str, before: str) -> bool:
    """«… лабу узнать …», «… билет оплатить …»: an infinitive two words or more after the question word, the
    word before it no «надо», «мне» of the question itself."""
    return (bool(_INFINITIVE_RE.fullmatch(word)) and not _NOT_INFINITIVE_RE.fullmatch(word)
            and before not in MODALS)


def is_chatter(text: str) -> bool:
    """«привет», «спасибо», «ок», «понял, спасибо», «👍»: nothing to keep and nothing to answer."""
    words = [w[0] for w in _words(text)]
    if not words:
        return bool(text.strip())
    return len(words) <= CHATTER_WORDS and all(w in CHATTER or _LAUGH_RE.fullmatch(w) for w in words)


def no_deed(text: str) -> bool:
    """Not to be kept as a deed while the model is out: a question or chatter."""
    return is_question(text) or is_chatter(text)
