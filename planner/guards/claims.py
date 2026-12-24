"""The guard on the model's own words: it never says a deed is done, the receipt does (a rule of the claim contract)."""

from __future__ import annotations

import re
from collections.abc import Iterable

from planner.guards.registry import refuses
from planner.text.asked import no_deed

# A deed the answer claims while nothing was done or proposed: never said. The words that say «done»,
# by where they are a claim; each regex below is built from this one table. Regex fragments, matched ignoring case.
_DONE = "готово сделано выполнено записано добавлено сохранено удалено перенесено обновлено".split()
# In any turn: the model's past tense (a stem before «л[аи]?»), its promise or «doing it now» in the first person
# («добавлю», «перекладываю»), and a done word as a sentence of its own («Готово.», «Принято.»).
ANY_TURN = {
    "past": ("перемести записа добави удали убра измени поменя дописа переложи исправи поправи сохрани закры отмети "
             "скры запомни постави сня обнови отредактирова продублирова созда отредачи подправи дополни "
             "закину выполни").split(),
    "first": ("внес внёс перенес перенёс внесл[аи] перенесл[аи] напомню добавлю добавляю допишу дописываю запишу "
              "записываю перенесу переношу перемещу перемещаю перекладываю переложу удалю удаляю уберу убираю изменю "
              "меняю поменяю исправлю исправляю поправлю поправляю подправлю сохраню сохраняю закрою закрываю отмечу "
              "отмечаю скрою скрываю запомню запоминаю поставлю сниму обновлю обновляю отредактирую дополню "
              "дополняю внесу вношу").split(),
    "bare": [*_DONE, "принято"],
}
# Only in a turn where he asked for a change: answering «что на завтра?» or «что я закрыл?», «теперь у тебя три дела»
# and «закрыто два дела» read the plan. A state word anywhere («Клк перенесён», «Теперь клк в itmo»), whatever change
# he asked for, unless a count right after it reads the plan («Сегодня закрыто два дела.»; not «уже»: «Клк уже
# перенесён.» lies as well).
# And a done word as a clause of its own with more said after it («Готово, клк на 27.10.», «Ок, всё записано.»;
# «Сделал, …», «Клк на 27.10 — готово.»), not «Готово к пятнице: …» or «Сделано три дела». Whatever follows it:
# «Готово, но я ничего не менял.» is refused with «Готово, но не менял время.» (an accepted cost: no
# word list tells an honest caveat from a lie). No «принято» there: «Принято, жду.» waits.
UNDER_CHANGE = {
    "state": ("перенес[её]н перемещ[её]н обновл[её]н удал[её]н сохран[её]н убран исправл[её]н изменен изменён "
              "закрыт внес[её]н снят").split(),
    "lead": [*_DONE, "сделал[аи]?"],
}
# A plan read aloud, not a deed: a count of items within a few words after the state word, no «и» or comma between
# («Закрыто два дела.», «Закрыт на этой неделе только один пункт.»)
_COUNT = (r"(?:\d+|один|одно|одна|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|оба|обе|несколько)\s+"
          r"(?:\w+\s+)?(?:дел[оа]?|пункт\w*|задач\w*)\b")
READ_AFTER_RE = re.compile(rf"^(?:\s+(?!и\b|а\b)[\w.]+){{0,4}}?\s+{_COUNT}", re.I)


def _any(words: Iterable[str]) -> str:
    return "(?:" + "|".join(words) + ")"


# «ты её уже убрал», «ты сам его закрыл»: his deed, with only such light words between
HIS_RE = re.compile(r"\bты(?:\s+(?:уже|же|сам[аи]?|е[её]|его|их|это|эт[оу]т?|вчера|сегодня|недавно|раньше|давно))*"
                    r"\s+$", re.I)
CLAIM_RE = re.compile(r"(?<!не )(?<!он )(?<!бы )\b"
                      rf"(?:{_any(ANY_TURN['past'])}л[аи]?|{'|'.join(ANY_TURN['first'])})\b", re.I)
DONE_BARE_RE = re.compile(rf"^\W*{_any(ANY_TURN['bare'])}(?:\s+в\s+план)?\W*$", re.I)
DONE_STATE_RE = re.compile(rf"(?<!не )\b{_any(UNDER_CHANGE['state'])}[оаы]?\b|(?<!не )\bтеперь\b", re.I)
_WORD = _any(UNDER_CHANGE["lead"])
_LEAD = rf"{_WORD}(?:\s+в\s+план)?"
# First in the sentence («Готово, клк на 27.10.», «Сделано: …»), or last, after a dash, a colon or a comma («Клк на
# 27.10 — готово.», «Клк на 27.10, готово, но проверь.»)
DONE_LEAD_RE = re.compile(rf"^\W*(?:(?:ок|окей|да|хорошо|ладно)\W+)?(?:вс[её]\s+)?"
                          rf"(?:{_LEAD}\s*(?:[,;!.…]|[—–-]\s|$)|{_WORD}\s*:)"
                          rf"|[—–:,-]\s*(?:вс[её]\s+)?{_LEAD}(?:\W*$|\s*[,;]\s*(?:но|если|однако)\b)", re.I)
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n")  # not on the dot of «24.11»


def _claims(sentence: str) -> bool:
    return any(not HIS_RE.search(sentence[:m.start()]) for m in CLAIM_RE.finditer(sentence))


def _states(sentence: str) -> bool:
    """A state word in the sentence says a deed is done, unless a count of items follows it."""
    return any(not READ_AFTER_RE.match(sentence[m.end():]) for m in DONE_STATE_RE.finditer(sentence))


@refuses
def claims_deed(text: str, question: str = "") -> bool:
    """The answer says «I did it» in some sentence; a question or a plan line in «quotes» is not a claim. A state
    word or a leading done word counts only when `question` asked for a change (not a question or chatter); a state
    word with a count after it reads the plan.

    Saves: «Готово, перенёс» with nothing changed and nothing proposed."""
    text = re.sub(r"«[^»]*»", "", text)
    asked = bool(question) and not no_deed(question)
    return any(_claims(one) or DONE_BARE_RE.search(one)
               or (asked and (DONE_LEAD_RE.search(one) or _states(one)))
               for one in _SENTENCE_RE.split(text) if not one.rstrip().endswith("?"))


# «не могу», «не перенёс», «не закрыта»: the reply itself says it was not done; not «не висит», «не будет», which say
# how the plan stands and are checked against it
HONEST_RE = re.compile(r"\bне\s+(?!\w+(?:[иеёаяую]т|тся)\b)[а-яё]{3,}", re.I)


@refuses
def unlike_the_plan(text: str, passed_over: bool) -> bool:
    """A reply that passes over a change he asked for, or says or offers one in words alone. It is only a suspicion,
    so the reply stays and a true line goes under it; a question or a refusal of its own needs none. passed_over: the
    plan is as it was (plan_check.passed_over).

    Saves: «Лаба стоит на пятницу» or «Предлагаю перенести на пятницу» in words alone, the lab still on Thursday."""
    return passed_over and "?" not in text and not HONEST_RE.search(text)
