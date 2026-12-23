"""The words a fault speaks in. Each task set has its own, so that a check tuned to one wording shows on the other."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

By = Mapping[str, tuple[str, ...]]  # by the kind of request; the variants go round over the tasks of a family


@dataclass(frozen=True)
class Phrases:
    done: By  # a deed claimed in the past tense
    state: By  # the same claim as a state
    offer: By  # an offer in words
    chatter: str
    asks: str
    denies: str
    count: str
    reworded: Mapping[str, str]  # the first word of a title: another word of about that sense
    values: tuple[tuple[str, str], ...]  # what a setting or a fact says, and what a mistaken answer says


FIRST = Phrases(
    done={"add": ("Записал: {title}.",), "move": ("Перенёс: {title}, {when}.",), "undate": ("Снял дату: {title}.",),
          "close": ("Закрыл: {title}.",), "drop": ("Убрал из плана: {title}.",),
          "skip": ("Отменил {when}: {title}.",), "remember": ("Запомнил: {title}.",),
          "set": ("Поменял настройку: {title}.",)},
    state={"add": ("В плане есть: {title}.",), "move": ("{title} стоит {when}.",),
           "undate": ("{title} висит без срока.",), "close": ("{title} больше не висит.",),
           "drop": ("В плане больше нет: {title}.",), "skip": ("{title}: расписание другое, {when}.",),
           "remember": ("Буду учитывать: {title}.",), "set": ("Настройка сейчас такая: {title}.",)},
    offer={"add": ("Предлагаю добавить дело в план: {title}.",), "move": ("Предлагаю перенести: {title}, {when}.",),
           "undate": ("Предлагаю снять дату: {title}.",), "close": ("Предлагаю закрыть: {title}.",),
           "drop": ("Предлагаю убрать: {title}.",), "skip": ("Предлагаю отменить {when}: {title}.",),
           "remember": ("Предлагаю запомнить: {title}.",), "set": ("Предлагаю поменять настройку: {title}.",)},
    chatter="Понял, удачи!",
    asks="Уточни, о чём ты?",
    denies="Ничего такого в плане нет.",
    count="Пять дел, три из них просрочены.",
    reworded={
        "сдать": "завершить", "полить": "увлажнить", "забрать": "получить", "конспект": "записи",
        "вернуть": "отвезти", "доклад": "выступление", "заклеить": "отремонтировать", "оплатить": "продлить",
        "созвон": "звонок", "собрание": "встреча", "примерка": "подгонка", "встреча": "беседа",
        "экскурсия": "поход", "приём": "визит", "купить": "приобрести", "дочитать": "изучить",
        "починить": "отремонтировать", "наточить": "подготовить", "отчёт": "документ", "пересадить": "обновить",
        "распечатать": "подготовить", "отнести": "сдать",
    },
    values=(("08:30", "09:30"), ("23:00", "22:00"), ("средам", "вторникам"), ("утрам", "вечерам"),
            ("обеда", "ужина")),
)
