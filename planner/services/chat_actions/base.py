"""What the parts of chat_actions share: the proposal, its preparation, the words the model writes its own way."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# The model writes days and course names its own way («чет питон лаба»); titles say «Python» and days are «чт».
WEEKDAY_SYNONYMS = {
    "пон": "пн", "понедельник": "пн", "вто": "вт", "вторник": "вт", "сре": "ср", "среда": "ср", "среду": "ср",
    "чет": "чт", "четверг": "чт", "пят": "пт", "пятница": "пт", "пятницу": "пт", "суб": "сб", "субб": "сб",
    "суббота": "сб", "субботу": "сб", "субботам": "сб", "вос": "вс", "воскресенье": "вс", "воскресеньям": "вс",
}
WORD_SYNONYMS = {"питон": "python", "питону": "python", "пайтон": "python",
                 "лабы": "лаба",
                 "контрольная": "кр", "контрольную": "кр", "контрольной": "кр",
                 "лабораторная": "лаба", "лабораторные": "лаба", "лаб": "лаба", "лекции": "лекция",
                 "практики": "практика", "практику": "практика", "клк": "коллок"}

_WORD_RE = re.compile(r"[\wё]+")


@dataclass(frozen=True)
class Proposed:
    kind: str
    arg: str


@dataclass(frozen=True)
class Prepared:
    """A proposal readied for «Да / Нет»: text — what to say instead of the model's answer (None: keep it);
    proposed — what goes under «Да» (None: nothing to propose); closing — the question to ask instead of «Сделать?»;
    caught — the classes a hide rule takes, shown before «Да»."""
    text: str | None = None
    proposed: Proposed | None = None
    closing: str | None = None
    caught: list[str] = field(default_factory=list)
