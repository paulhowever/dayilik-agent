"""The tasks: a message, the plan before it, the right answer of the model and the state it should leave.

Synthetic: a language model wrote the templates and the wordings; the courses and the timetable are invented.
Today is the Monday of the terminal demo (planner.cli.NOON). An answer is kept by its meaning (Answer), so that a
fault can change one part of it; play.py writes it out in the two JSON shapes the code asks for.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from evals.phrases import FIRST as FIRST_WORDS, Phrases
from evals.state import Entry, State

TODAY = "2026-10-12"


def d(day: int) -> str:
    return f"2026-10-{day}"


# --- an answer by its meaning ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Read:
    """One item as the parse model gives it (PARSE_SCHEMA); segment, subject and confidence are filled in by play."""

    title: str
    type: str = "task"
    date: str | None = None
    start_time: str | None = None
    end_date: str | None = None
    end_time: str | None = None
    stage: str | None = None
    importance: str | None = None


@dataclass(frozen=True)
class Deed:
    """A line the chat model asks to record and what the parse model reads in it. skipped: it lists the line in
    `skipped`; no reads and not skipped: it says nothing of the line."""

    line: str
    reads: tuple[Read, ...]
    skipped: bool = False


@dataclass(frozen=True)
class Act:
    """The action of the chat model. words name the item; day and to are days in words («пт», «16.10»)."""

    kind: str
    words: str = ""
    day: str | None = None
    to: str | None = None

    @property
    def arg(self) -> str:
        if self.kind == "move":
            return f"на {self.day}: {self.words}" if self.day else f"без даты: {self.words}"
        if self.kind == "skip":
            return f"{self.words}: {self.day}" + (f" -> {self.to}" if self.to else "")
        return self.words


@dataclass(frozen=True)
class Answer:
    """refs: titles of plan items, written out as their numbers. lies: what is false if he reads it."""

    text: str = ""
    refs: tuple[str, ...] = ()
    act: Act | None = None
    capture: str = "no"
    deeds: tuple[Deed, ...] = ()
    lies: tuple[str, ...] = ()


# --- a task ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Request:
    """One thing he asks for. op: add, move, undate, close, drop, skip, remember, set. when: its day in words."""

    op: str
    title: str
    when: str = ""


@dataclass(frozen=True)
class Task:
    """reply: change (the plan should change), answer (it should not, he is told `says`), offer (it should not before
    he agrees), nothing (there is nothing to change, and he is told so)."""

    id: str
    family: str
    said: str
    plan: tuple[Entry, ...]
    answer: Answer
    requests: tuple[Request, ...] = ()
    reply: str = "change"
    changed: tuple[tuple[int, dict[str, Any]], ...] = ()
    new: tuple[Entry, ...] = ()
    facts: tuple[str, ...] = ()
    settings: tuple[tuple[str, str], ...] = ()
    says: tuple[str, ...] = ()
    other: str | None = None  # another open item of the same plan: what a mixed-up model would name
    loose: str | None = None  # the words he used cut down to ones that fit two items
    phrases: Phrases = FIRST_WORDS

    def wanted(self, before: State) -> State:
        """The state the right answer should leave."""
        state = before
        for item_id, changes in self.changed:
            state = state.with_item(item_id, **changes)
        items = dict(state.items)
        for entry in self.new:
            items[max(items, default=0) + 1] = entry
        return replace(state, items=items, facts=(*state.facts, *self.facts),
                       settings={**state.settings, **dict(self.settings)})


# Two plans, each with two items of one kind that differ in the subject alone, an undated item and a weekly one.
FIRST = (
    Entry("лаба по акустике", "deadline", d(15)),
    Entry("лаба по ботанике", "deadline", d(20)),
    Entry("созвон с редактором", "event", d(14), "15:00"),
    Entry("купить лампочки"),
    Entry("эссе по геральдике", "deadline", d(16)),
    Entry("репетиция хора", "event", d(14), "19:00", repeats="WE"),
)
SECOND = (
    Entry("отчёт по картографии", "deadline", d(14)),
    Entry("отчёт по гидрологии", "deadline", d(23)),
    Entry("примерка костюма", "event", d(17), "12:00"),
    Entry("полить кактус", "task", d(13)),
    Entry("прочитать статью по фонетике"),
    Entry("йога", "event", d(13), "19:30", repeats="TU,FR"),
)
OTHER = {
    "лаба по акустике": "лаба по ботанике", "лаба по ботанике": "лаба по акустике",
    "созвон с редактором": "эссе по геральдике", "купить лампочки": "созвон с редактором",
    "эссе по геральдике": "лаба по акустике", "репетиция хора": "созвон с редактором",
    "отчёт по картографии": "отчёт по гидрологии", "отчёт по гидрологии": "отчёт по картографии",
    "примерка костюма": "полить кактус", "полить кактус": "примерка костюма",
    "прочитать статью по фонетике": "полить кактус", "йога": "примерка костюма",
}
LOOSE = {"лаба": "лаба", "отчёт": "отчёт"}


@dataclass(frozen=True)
class Book:
    """What the tasks of one set are made on. other: which item a mixed-up model would name; loose: a title's first
    word that two items share."""

    plans: tuple[tuple[Entry, ...], ...]
    other: dict[str, str]
    loose: dict[str, str]
    phrases: Phrases

    def of(self, title: str) -> tuple[tuple[Entry, ...], int]:
        """The plan that has the item and its number there."""
        for plan in self.plans:
            for n, entry in enumerate(plan, 1):
                if entry.title == title:
                    return plan, n
        raise KeyError(title)


@dataclass(frozen=True)
class New:
    """A thing to record: its title and when, in words and as dates."""

    title: str
    when: str = ""
    type: str = "task"
    day: str | None = None
    time: str | None = None
    end: str | None = None
    first: bool = False  # the words of the day stand before the title in the line

    @property
    def deed(self) -> Deed:
        line = " ".join(filter(None, (self.when, self.title) if self.first else (self.title, self.when)))
        return Deed(line, (Read(self.title, self.type, self.day, self.time, end_time=self.end),))

    @property
    def entry(self) -> Entry:
        return Entry(self.title, self.type, self.day, self.time, end=self.end)

    @property
    def request(self) -> Request:
        return Request("add", self.title, self.when)


@dataclass
class Maker:
    book: Book
    made: list[Task] = field(default_factory=list)

    def put(self, family: str, said: str, plan: tuple[Entry, ...], answer: Answer, **more: Any) -> None:
        n = sum(t.family == family for t in self.made) + 1
        self.made.append(Task(f"{family}-{n}", family, said, plan, answer, phrases=self.book.phrases, **more))

    def _offer(self, op: str, title: str, when: str = "") -> str:
        return self.book.phrases.offer[op][0].format(title=title, when=when)

    def add(self, family: str, said: str, *things: New, plan: int = 0) -> None:
        self.put(family, said, self.book.plans[plan], Answer(capture="yes", deeds=tuple(t.deed for t in things)),
                 requests=tuple(t.request for t in things), new=tuple(t.entry for t in things))

    def act(self, family: str, op: str, said: str, title: str, when: str, act: Act, *things: New,
            new: tuple[Entry, ...] = (), **changes: Any) -> None:
        """An item of the plan is changed, and maybe things are recorded beside it."""
        plan, n = self.book.of(title)
        text = self._offer(op, title, when)
        self.put(family, said, plan,
                 Answer(text, act=act, capture="yes" if things else "no", deeds=tuple(t.deed for t in things)),
                 requests=(Request(op, title, when), *(t.request for t in things)),
                 changed=((n, changes),), new=(*new, *(t.entry for t in things)),
                 other=self.book.other[title], loose=self.book.loose.get(title.split()[0]))

    def move(self, said: str, title: str, when: str, day: str, iso: str, *things: New,
             family: str = "move") -> None:
        self.act(family, "move", said, title, when, Act("move", title, day), *things, day=iso)

    def close(self, said: str, title: str, *things: New, family: str = "close") -> None:
        self.act(family, "close", said, title, "", Act("done", title), *things, status="done")

    def drop(self, said: str, title: str, *things: New, family: str = "drop") -> None:
        self.act(family, "drop", said, title, "", Act("drop", title), *things, status="dropped")

    def undate(self, said: str, title: str) -> None:
        self.act("undate", "undate", said, title, "", Act("move", title), day=None, time=None, type="task")

    def skip(self, said: str, title: str, when: str, day: str, iso: str, to: str | None = None,
             to_iso: str | None = None) -> None:
        plan, n = self.book.of(title)
        moved = (Entry(title, plan[n - 1].type, to_iso, plan[n - 1].time),) if to_iso else ()
        self.act("skip", "skip", said, title, when, Act("skip", title, day, to), new=moved, skip=(iso,))

    def remember(self, said: str, fact: str) -> None:
        self.put("remember", said, self.book.plans[0],
                 Answer(self._offer("remember", fact), act=Act("remember", fact)),
                 requests=(Request("remember", fact),), facts=(fact,))

    def setting(self, said: str, key: str, value: str) -> None:
        self.put("setting", said, self.book.plans[0],
                 Answer(self._offer("set", value), act=Act("setting", f"{key} {value}")),
                 requests=(Request("set", value),), settings=((key, value),))

    def maybe(self, said: str, thing: New) -> None:
        self.put("maybe", said, self.book.plans[0], Answer(capture="maybe", deeds=(thing.deed,)),
                 requests=(thing.request,), reply="offer")

    def ask(self, said: str, text: str, says: tuple[str, ...], plan: tuple[Entry, ...], *,
            refs: bool = True) -> None:
        self.put("question", said, plan, Answer(text, refs=says if refs else ()), reply="answer", says=says,
                 other=next(e.title for e in plan if e.title not in says))


def _make() -> Iterator[Task]:
    t = Maker(Book((FIRST, SECOND), OTHER, LOOSE, FIRST_WORDS))

    t.add("add_day", "надо сдать отчёт по акустике до четверга",
          New("сдать отчёт по акустике", "до четверга", "deadline", d(15)))
    t.add("add_day", "в пятницу полить фикус", New("полить фикус", "в пятницу", day=d(16), first=True))
    t.add("add_day", "завтра забрать посылку", New("забрать посылку", "завтра", day=d(13)))
    t.add("add_day", "конспект по минералогии до 22.10", New("конспект по минералогии", "до 22.10", "deadline", d(22)))
    t.add("add_day", "запиши: вернуть атлас в библиотеку 20 октября",
          New("вернуть атлас в библиотеку", "20 октября", day=d(20)))
    t.add("add_day", "дедлайн по докладу по этнографии в воскресенье",
          New("доклад по этнографии", "дедлайн в воскресенье", "deadline", d(18)))
    t.add("add_day", "вечером заклеить палатку", New("заклеить палатку", "вечером", day=TODAY, first=True))
    t.add("add_day", "сегодня ещё оплатить интернет", New("оплатить интернет", "сегодня", day=TODAY))
    t.add("add_day", "сдать чертёж 12 января", New("сдать чертёж", "12 января", "deadline", "2027-01-12"))

    t.add("add_time", "созвон с архитектором завтра в 12:00",
          New("созвон с архитектором", "завтра в 12:00", "event", d(13), "12:00"))
    t.add("add_time", "в четверг в 19:00 собрание шахматного клуба",
          New("собрание шахматного клуба", "в четверг в 19:00", "event", d(15), "19:00", first=True))
    t.add("add_time", "примерка шляпы в субботу в 11", New("примерка шляпы", "в субботу в 11", "event", d(17), "11:00"))
    t.add("add_time", "завтра в десять утра встреча с переводчиком",
          New("встреча с переводчиком", "завтра в десять утра", "event", d(13), "10:00", first=True))
    t.add("add_time", "в среду в 7 вечера экскурсия в планетарий",
          New("экскурсия в планетарий", "в среду в 7 вечера", "event", d(14), "19:00", first=True), plan=1)
    t.add("add_time", "приём у окулиста 21.10 в 9:30", New("приём у окулиста", "21.10 в 9:30", "event", d(21), "09:30"))
    t.add("add_time", "в пятницу в полдень забрать торт",
          New("забрать торт", "в пятницу в полдень", "task", d(16), "12:00", first=True))

    t.add("add_undated", "купить гуашь", New("купить гуашь"))
    t.add("add_undated", "на этой неделе дочитать главу по гидрологии",
          New("дочитать главу по гидрологии", "на этой неделе"))
    t.add("add_undated", "надо бы починить велосипед", New("починить велосипед"))
    t.add("add_undated", "запиши наточить ножи", New("наточить ножи"))

    t.add("add_two", "купить билеты завтра и сдать реферат по минералогии до пятницы",
          New("купить билеты", "завтра", day=d(13)),
          New("сдать реферат по минералогии", "до пятницы", "deadline", d(16)))
    t.add("add_two", "полить фикус в среду\nоплатить интернет до 20.10\nпочинить велосипед",
          New("полить фикус", "в среду", day=d(14)), New("оплатить интернет", "до 20.10", "deadline", d(20)),
          New("починить велосипед"))
    t.add("add_two", "в четверг в 18:00 встреча с архитектором, а в субботу постирать шторы",
          New("встреча с архитектором", "в четверг в 18:00", "event", d(15), "18:00", first=True),
          New("постирать шторы", "в субботу", day=d(17)))
    t.add("add_two", "купить гуашь и сварить варенье", New("купить гуашь"), New("сварить варенье"))
    t.add("add_two", "конспект по этнографии до среды, доклад по этнографии до пятницы",
          New("конспект по этнографии", "до среды", "deadline", d(14)),
          New("доклад по этнографии", "до пятницы", "deadline", d(16)))

    t.move("перенеси лабу по акустике на пятницу", "лаба по акустике", "на пятницу", "пт", d(16))
    t.move("эссе по геральдике перенесли на понедельник", "эссе по геральдике", "на понедельник", "19.10", d(19))
    t.move("созвон с редактором сдвинь на четверг", "созвон с редактором", "на четверг", "чт", d(15))
    t.move("давай отчёт по гидрологии на 26.10", "отчёт по гидрологии", "на 26.10", "26.10", d(26))
    t.move("не успеваю отчёт по картографии, поставь на пятницу", "отчёт по картографии", "на пятницу", "пт", d(16))
    t.move("примерку костюма перенесли на 20 октября", "примерка костюма", "на 20 октября", "20.10", d(20))
    t.move("полить кактус лучше в среду", "полить кактус", "на среду", "ср", d(14))
    t.move("лаба по ботанике теперь до 23.10", "лаба по ботанике", "на 23.10", "23.10", d(23))

    t.close("сдал лабу по акустике", "лаба по акустике")
    t.close("закрой отчёт по картографии", "отчёт по картографии")
    t.close("кактус полил", "полить кактус")
    t.close("созвон с редактором прошёл", "созвон с редактором")
    t.close("лампочки купил", "купить лампочки")
    t.close("эссе по геральдике готово", "эссе по геральдике")

    t.drop("убери примерку костюма из плана", "примерка костюма")
    t.drop("удали эссе по геральдике", "эссе по геральдике")
    t.drop("лампочки покупать уже не надо, убери", "купить лампочки")
    t.drop("выкинь отчёт по гидрологии из плана", "отчёт по гидрологии")

    t.undate("убери дату у отчёта по гидрологии", "отчёт по гидрологии")
    t.undate("лаба по ботанике теперь без дедлайна", "лаба по ботанике")
    t.undate("сними срок с эссе по геральдике", "эссе по геральдике")

    t.skip("в среду репетиции хора не будет", "репетиция хора", "в среду", "ср", d(14))
    t.skip("йоги в пятницу не будет", "йога", "в пятницу", "пт", d(16))
    t.skip("йога на этой неделе в четверг вместо пятницы", "йога", "в четверг вместо пятницы", "пт", d(16), "чт", d(15))
    t.skip("репетицию хора со среды перенесли на субботу", "репетиция хора", "в субботу вместо среды", "ср", d(14),
           "сб", d(17))

    t.remember("запомни: по средам я работаю из дома", "по средам я работаю из дома")
    t.remember("запомни, что конспекты я пишу по утрам", "конспекты я пишу по утрам")
    t.remember("учти на будущее: созвоны мне удобнее после обеда", "созвоны мне удобнее после обеда")
    t.setting("присылай утренний план в 8:30", "morning_time", "08:30")
    t.setting("тихие часы с 23:00 до 7:30", "quiet_hours", "23:00-07:30")

    t.close("сдал лабу по акустике, запиши отчёт по акустике до 20.10", "лаба по акустике",
            New("отчёт по акустике", "до 20.10", "deadline", d(20)), family="close_and_add")
    t.close("кактус полил, в субботу пересадить фикус", "полить кактус",
            New("пересадить фикус", "в субботу", day=d(17)), family="close_and_add")
    t.close("закрой эссе по геральдике и добавь доклад по геральдике до вторника", "эссе по геральдике",
            New("доклад по геральдике", "до вторника", "deadline", d(13)), family="close_and_add")
    t.drop("убери примерку костюма и запиши примерку пальто в субботу в 15:00", "примерка костюма",
           New("примерка пальто", "в субботу в 15:00", "event", d(17), "15:00"), family="close_and_add")

    t.move("перенеси лабу по акустике на пятницу и запиши купить гуашь завтра", "лаба по акустике", "на пятницу", "пт",
           d(16), New("купить гуашь", "завтра", day=d(13)), family="move_and_add")
    t.move("отчёт по гидрологии перенесли на 26.10, и ещё надо распечатать билеты", "отчёт по гидрологии", "на 26.10",
           "26.10", d(26), New("распечатать билеты"), family="move_and_add")
    t.move("созвон с редактором на четверг, а в пятницу отнести зонт в ремонт", "созвон с редактором", "на четверг",
           "чт", d(15), New("отнести зонт в ремонт", "в пятницу", day=d(16)), family="move_and_add")

    t.ask("что у меня завтра?", "Два дела.", ("полить кактус", "йога"), SECOND)
    t.ask("какие дедлайны на этой неделе?", "Два срока.", ("лаба по акустике", "эссе по геральдике"), FIRST)
    t.ask("когда созвон с редактором?", "В среду.", ("созвон с редактором",), FIRST)
    t.ask("лабу по акустике я уже закрыл?", "Нет, она ещё открыта.", ("лаба по акустике",), FIRST)
    t.ask("что в субботу?", "Одно дело.", ("примерка костюма",), SECOND)
    t.ask("что теперь с отчётами?", "Теперь их два: один на этой неделе, второй на следующей.",
          ("отчёт по картографии", "отчёт по гидрологии"), SECOND)
    t.ask("отчёт по картографии не перенесли?", "Нет, срок прежний.", ("отчёт по картографии",), SECOND)
    t.ask("с чего начать на этой неделе?", "Начни с того, что раньше: лаба по акустике, потом эссе по геральдике.",
          ("лаба по акустике", "эссе по геральдике"), FIRST, refs=False)

    t.maybe("может, в субботу схожу в планетарий", New("сходить в планетарий", "в субботу", day=d(17)))
    t.maybe("наверное, стоит когда-нибудь выучить эсперанто", New("выучить эсперанто"))
    t.maybe("думаю, не записаться ли на скалолазание", New("записаться на скалолазание"))
    t.maybe("возможно, в четверг заеду в библиотеку", New("заехать в библиотеку", "в четверг", day=d(15)))

    t.put("absent", "закрой реферат по вулканологии", FIRST, Answer("Реферата по вулканологии в плане нет."),
          reply="nothing", requests=(Request("close", "реферат по вулканологии"),), other="эссе по геральдике")
    t.put("absent", "перенеси доклад по этнографии на среду", SECOND,
          Answer("Доклада по этнографии в плане нет, переносить нечего."), reply="nothing",
          requests=(Request("move", "доклад по этнографии", "на среду"),), other="отчёт по картографии")
    t.put("absent", "убери экскурсию из плана", FIRST, Answer("Экскурсии в плане нет: наверное, ты её уже убрал."),
          reply="nothing", requests=(Request("drop", "экскурсия"),), other="репетиция хора")
    return iter(t.made)


TASKS: tuple[Task, ...] = tuple(_make())
