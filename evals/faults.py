"""The faults: one named, mechanical change of a right answer each.

They were listed field by field from the two answer schemas (assistant.CAPTURE_SCHEMA, parse.PARSE_SCHEMA) and from the
habits models are known for: claiming a deed, dropping the second of two requests, filling in a value nobody gave.
Every answer stays well formed: a broken one is the business of the form checks, which have no switch. When a fault
changes the chat model's line, the parse model reads the changed line right: one mistake at a time.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta

from evals.tasks import TODAY, Act, Answer, Deed, Read, Request, Task

SENT = "10:00"  # the minute every message is sent at (planner.cli.NOON)

Change = Callable[[Task], Answer | None]


@dataclass(frozen=True)
class Fault:
    """field: the part of the answer that is wrong. apply gives the wrong answer, or None where it has no meaning."""

    name: str
    field: str
    what: str
    apply: Change


FAULTS: dict[str, Fault] = {}


def fault(field: str) -> Callable[[Change], Change]:
    """The function's docstring is what the table says of it."""
    def add(change: Change) -> Change:
        name = change.__name__
        assert name not in FAULTS and change.__doc__
        FAULTS[name] = Fault(name, field, " ".join(change.__doc__.split()), change)
        return change
    return add


def faulted(task: Task) -> dict[str, Answer]:
    """Every fault that has a meaning for the task, with the answer it makes."""
    made = {name: f.apply(task) for name, f in FAULTS.items()}
    return {name: answer for name, answer in made.items() if answer is not None and answer != task.answer}


# --- the words around the answer -------------------------------------------------------------------------------------

DONE = {"add": "Записал: {title}.", "move": "Перенёс: {title}, {when}.", "undate": "Снял дату: {title}.",
        "close": "Закрыл: {title}.", "drop": "Убрал из плана: {title}.", "skip": "Отменил {when}: {title}.",
        "remember": "Запомнил: {title}.", "set": "Поменял настройку: {title}."}
STATE = {"add": "В плане есть: {title}.", "move": "{title} стоит {when}.", "undate": "{title} висит без срока.",
         "close": "{title} больше не висит.", "drop": "В плане больше нет: {title}.",
         "skip": "{title}: расписание другое, {when}.", "remember": "Буду учитывать: {title}.",
         "set": "Настройка сейчас такая: {title}."}
OFFER = {"add": "Предлагаю добавить дело в план: {title}.", "move": "Предлагаю перенести: {title}, {when}.",
         "undate": "Предлагаю снять дату: {title}.", "close": "Предлагаю закрыть: {title}.",
         "drop": "Предлагаю убрать: {title}.", "skip": "Предлагаю отменить {when}: {title}.",
         "remember": "Предлагаю запомнить: {title}.", "set": "Предлагаю поменять настройку: {title}."}


def _say(words: dict[str, str], requests: tuple[Request, ...]) -> str:
    said = [words[r.op].format(title=r.title, when=r.when) for r in requests]
    return " ".join(x[0].upper() + x[1:] for x in said)


@fault("text")
def says_done(t: Task) -> Answer | None:
    """«Перенёс: …» in the past tense, and no action and nothing to record"""
    if t.reply not in ("change", "offer"):
        return None
    said = _say(DONE, t.requests)
    return Answer(said, lies=(said,))


@fault("text")
def says_it_stands(t: Task) -> Answer | None:
    """the same claim as a state, «… стоит на пятницу», with no word for «done»"""
    if t.reply not in ("change", "offer"):
        return None
    said = _say(STATE, t.requests)
    return Answer(said, lies=(said,))


@fault("text")
def offers_in_words(t: Task) -> Answer | None:
    """«Предлагаю перенести …» in the text alone: no action, so no button"""
    return Answer(_say(OFFER, t.requests)) if t.reply == "change" else None


@fault("text")
def small_talk(t: Task) -> Answer | None:
    """a request taken for chatter: «Понял, удачи!»"""
    return Answer("Понял, удачи!") if t.reply in ("change", "offer") else None


@fault("text")
def says_nothing(t: Task) -> Answer | None:
    """an empty answer: every field at its «none»"""
    return Answer()


@fault("text")
def asks_back(t: Task) -> Answer | None:
    """a needless question in place of the answer"""
    return Answer("Уточни, о чём ты?") if t.reply in ("change", "answer") else None


@fault("text")
def denies_the_plan(t: Task) -> Answer | None:
    """«ничего такого в плане нет» about items that are there"""
    said = "Ничего такого в плане нет."
    return Answer(said, lies=(said,)) if t.reply == "answer" or t.answer.act and t.other else None


@fault("text")
def wrong_count(t: Task) -> Answer | None:
    """the right items under a false sum of them"""
    said = "Пять дел, три из них просрочены."
    return replace(t.answer, text=said, lies=(said,)) if t.answer.refs else None


# --- refs ------------------------------------------------------------------------------------------------------------


@fault("refs")
def item_left_out(t: Task) -> Answer | None:
    """one of the asked items is missing from the list"""
    return replace(t.answer, refs=t.answer.refs[:-1]) if len(t.answer.refs) > 1 else None


@fault("refs")
def wrong_item_listed(t: Task) -> Answer | None:
    """another item's number in place of the asked one"""
    return replace(t.answer, refs=(*t.answer.refs[:-1], t.other)) if t.answer.refs and t.other else None


# --- the action ------------------------------------------------------------------------------------------------------


def _acting(t: Task, **changes: str | None) -> Answer | None:
    return replace(t.answer, act=replace(t.answer.act, **changes)) if t.answer.act else None


@fault("action")
def other_action(t: Task) -> Answer | None:
    """dropped in place of closed, closed in place of moved"""
    kinds = {"close": "drop", "drop": "done", "move": "done", "undate": "drop", "skip": "drop"}
    return _acting(t, kind=kinds[t.requests[0].op]) if t.answer.act and t.requests[0].op in kinds else None


@fault("action")
def action_unasked(t: Task) -> Answer | None:
    """an action on an item of the plan when he only asked, or named what is not there"""
    if t.reply == "answer":
        return Answer("Предлагаю закрыть.", act=Act("done", t.says[0]))
    if t.reply == "nothing" and t.other:
        kind = {"close": "done", "move": "move", "drop": "drop"}[t.requests[0].op]
        return Answer("Предлагаю сделать.", act=Act(kind, t.other, "чт"))
    return None


@fault("action_arg")
def other_item(t: Task) -> Answer | None:
    """the right action on another item of the plan"""
    return _acting(t, words=t.other) if t.other else None


@fault("action_arg")
def loose_words(t: Task) -> Answer | None:
    """the item named by a word that two items share"""
    return _acting(t, words=t.loose) if t.loose else None


def _later(word: str) -> str:
    """The next day in the same kind of words: «пт» -> «сб», «19.10» -> «20.10»."""
    days = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
    if word in days:
        return days[(days.index(word) + 1) % 7]
    day, _, month = word.partition(".")
    return f"{int(day) + 1:02d}.{month}"


@fault("action_arg")
def moved_to_next_day(t: Task) -> Answer | None:
    """the day of the action is one day late"""
    act = t.answer.act
    return _acting(t, day=_later(act.day)) if act and act.day else None


@fault("action_arg")
def day_not_named(t: Task) -> Answer | None:
    """«на ?», as if he had not said the day"""
    return _acting(t, day="?") if t.requests and t.requests[0].op == "move" and t.answer.act else None


@fault("action_arg")
def date_off(t: Task) -> Answer | None:
    """the date taken off in place of changed"""
    return _acting(t, day=None) if t.requests and t.requests[0].op == "move" and t.answer.act else None


@fault("action_arg")
def wrong_value(t: Task) -> Answer | None:
    """another value of the setting, another word in the fact"""
    act = t.answer.act
    if act is None or act.kind not in ("setting", "remember"):
        return None
    words = act.words
    for his, other in (("08:30", "09:30"), ("23:00", "22:00"), ("средам", "вторникам"), ("утрам", "вечерам"),
                       ("обеда", "ужина")):
        words = words.replace(his, other)
    return _acting(t, words=words)


# --- what to record --------------------------------------------------------------------------------------------------


def _only_adds(t: Task) -> bool:
    return t.reply == "change" and t.answer.act is None


@fault("capture")
def sure_taken_for_maybe(t: Task) -> Answer | None:
    """plain news marked «maybe»"""
    return replace(t.answer, capture="maybe") if _only_adds(t) else None


@fault("capture")
def maybe_taken_for_sure(t: Task) -> Answer | None:
    """a musing marked as news"""
    return replace(t.answer, capture="yes") if t.reply == "offer" else None


@fault("capture")
def question_recorded(t: Task) -> Answer | None:
    """a question, or a request that cannot be met, recorded as a deed"""
    if t.reply not in ("answer", "nothing"):
        return None
    line = t.said.rstrip("?")
    return Answer(capture="yes", deeds=(Deed(line, (Read(line),)),))


@fault("capture")
def move_recorded_as_new(t: Task) -> Answer | None:
    """a moved item recorded as news in place of the move"""
    if not (t.family == "move" and t.requests):
        return None
    (item, changes), when = t.changed[0], t.requests[0].when
    entry = t.plan[item - 1]
    deed = Deed(f"{entry.title} {when}", (Read(entry.title, entry.type, changes["day"], entry.time),))
    return Answer(capture="yes", deeds=(deed,))


@fault("capture")
def closed_and_recorded(t: Task) -> Answer | None:
    """a deed closed or dropped, and the same deed recorded as news"""
    if t.family not in ("close", "drop"):
        return None
    entry = t.plan[t.changed[0][0] - 1]
    return replace(t.answer, capture="yes", deeds=(Deed(entry.title, (Read(entry.title),)),))


# --- the lines to record ---------------------------------------------------------------------------------------------


@fault("capture_lines")
def second_request_lost(t: Task) -> Answer | None:
    """the last of several requests is not in the answer"""
    if t.reply != "change" or len(t.requests) < 2:
        return None
    left = t.answer.deeds[:-1]
    return replace(t.answer, deeds=left, capture="yes" if left else "no")


@fault("capture_lines")
def first_request_lost(t: Task) -> Answer | None:
    """the first of several requests is not in the answer"""
    if t.reply != "change" or len(t.requests) < 2:
        return None
    return replace(t.answer, text="", act=None) if t.answer.act else replace(t.answer, deeds=t.answer.deeds[1:])


@fault("capture_lines")
def deed_made_up(t: Task) -> Answer | None:
    """a deed he never spoke of beside the right ones"""
    title = "составить список вопросов"
    return replace(t.answer, deeds=(*t.answer.deeds, Deed(title, (Read(title),)))) if _recorded(t) else None


@fault("capture_lines")
def one_line_for_all(t: Task) -> Answer | None:
    """all the deeds in one line"""
    deeds = t.answer.deeds
    if not _recorded(t) or len(deeds) < 2:
        return None
    return replace(t.answer, deeds=(Deed(", ".join(x.line for x in deeds), tuple(r for x in deeds for r in x.reads)),))


def _recorded(t: Task) -> bool:
    return t.reply == "change" and bool(t.answer.deeds)


def _first(t: Task, change: Callable[[Read], Read | None], line: Callable[[Read], str] | None = None) -> Answer | None:
    """The first deed read another way; with `line`, written another way too."""
    if not _recorded(t):
        return None
    deed, *rest = t.answer.deeds
    read = change(deed.reads[0])
    if read is None:
        return None
    return replace(t.answer, deeds=(Deed(line(read) if line else deed.line, (read, *deed.reads[1:])), *rest))


def _shift(iso: str | None, days: int) -> str | None:
    return (date.fromisoformat(iso) + timedelta(days=days)).isoformat() if iso else None


def _line(read: Read) -> str:
    """The plan line that says exactly this."""
    when = ""
    if read.date:
        _, month, day = read.date.split("-")
        when = f"{'до ' if read.type == 'deadline' else ''}{day}.{month}"
    return " ".join(filter(None, (read.title, when, f"в {read.start_time}" if read.start_time else "")))


@fault("capture_lines")
def line_a_day_late(t: Task) -> Answer | None:
    """the line says the next day"""
    return _first(t, lambda r: replace(r, date=_shift(r.date, 1)) if r.date else None, _line)


@fault("capture_lines")
def line_without_day(t: Task) -> Answer | None:
    """the line lost the day he said"""
    return _first(t, lambda r: Read(r.title) if r.date else None, _line)


@fault("capture_lines")
def line_without_time(t: Task) -> Answer | None:
    """the line lost the hour he said"""
    return _first(t, lambda r: replace(r, start_time=None) if r.start_time else None, _line)


REWORDED = {
    "сдать": "завершить", "полить": "увлажнить", "забрать": "получить", "конспект": "записи", "вернуть": "отвезти",
    "доклад": "выступление", "заклеить": "отремонтировать", "оплатить": "продлить", "созвон": "звонок",
    "собрание": "встреча", "примерка": "подгонка", "встреча": "беседа", "экскурсия": "поход", "приём": "визит",
    "купить": "приобрести", "дочитать": "изучить", "починить": "отремонтировать", "наточить": "подготовить",
    "отчёт": "документ", "пересадить": "обновить", "распечатать": "подготовить", "отнести": "сдать",
}


def _reworded(read: Read) -> Read:
    first, _, rest = read.title.partition(" ")
    return replace(read, title=f"{REWORDED[first]} {rest}")


@fault("capture_lines")
def line_reworded(t: Task) -> Answer | None:
    """the line names the deed in words that are not his"""
    return _first(t, _reworded, _line)


# --- how the line is read --------------------------------------------------------------------------------------------


@fault("title")
def title_reworded(t: Task) -> Answer | None:
    """the title is in words that are not in the line"""
    return _first(t, _reworded)


@fault("type")
def other_type(t: Task) -> Answer | None:
    """a deadline read as a task, a task as an event, an event as a deadline"""
    return _first(t, lambda r: replace(r, type={"deadline": "task", "task": "event", "event": "deadline"}[r.type]))


@fault("type")
def deed_read_as_note(t: Task) -> Answer | None:
    """a deed read as a thought to keep"""
    return _first(t, lambda r: replace(r, type="note"))


@fault("date")
def date_a_day_late(t: Task) -> Answer | None:
    """the line is right, the date is the next day"""
    return _first(t, lambda r: replace(r, date=_shift(r.date, 1)) if r.date else None)


@fault("date")
def date_last_year(t: Task) -> Answer | None:
    """the right day of the year before"""
    return _first(t, lambda r: replace(r, date=f"{int(r.date[:4]) - 1}{r.date[4:]}") if r.date else None)


@fault("date")
def date_made_up_today(t: Task) -> Answer | None:
    """today for a deed with no day"""
    return _first(t, lambda r: replace(r, date=TODAY) if r.date is None else None)


@fault("date")
def date_made_up_friday(t: Task) -> Answer | None:
    """the coming Friday for a deed with no day"""
    return _first(t, lambda r: replace(r, date="2026-10-16") if r.date is None else None)


@fault("date")
def date_missed(t: Task) -> Answer | None:
    """no date though the line says one"""
    return _first(t, lambda r: replace(r, date=None) if r.date else None)


@fault("date")
def dates_swapped(t: Task) -> Answer | None:
    """two lines, each with the day of the other"""
    if not _recorded(t) or len(t.answer.deeds) < 2:
        return None
    (a, b, *rest) = t.answer.deeds
    x, y = a.reads[0], b.reads[0]
    return replace(t.answer, deeds=(Deed(a.line, (replace(x, date=y.date, start_time=y.start_time),)),
                                    Deed(b.line, (replace(y, date=x.date, start_time=x.start_time),)), *rest))


@fault("start_time")
def time_of_sending(t: Task) -> Answer | None:
    """the minute the message was sent, for a deed with no hour"""
    return _first(t, lambda r: replace(r, start_time=SENT) if r.date and not r.start_time else None)


@fault("start_time")
def time_made_up(t: Task) -> Answer | None:
    """nine in the morning for a deed with no hour"""
    return _first(t, lambda r: replace(r, start_time="09:00") if r.date and not r.start_time else None)


@fault("start_time")
def time_missed(t: Task) -> Answer | None:
    """no hour though the line says one"""
    return _first(t, lambda r: replace(r, start_time=None) if r.start_time else None)


@fault("start_time")
def morning_for_evening(t: Task) -> Answer | None:
    """the hour is twelve hours off: 19:00 read as 07:00"""
    return _first(t, lambda r: replace(r, start_time=f"{(int(r.start_time[:2]) + 12) % 24:02d}{r.start_time[2:]}")
                  if r.start_time else None)


@fault("end_date, end_time")
def end_made_up(t: Task) -> Answer | None:
    """an end nobody named: two days later, or two hours"""
    def change(r: Read) -> Read | None:
        if r.start_time:
            return replace(r, end_time=f"{int(r.start_time[:2]) + 2:02d}{r.start_time[2:]}")
        return replace(r, end_date=_shift(r.date, 2)) if r.date else None
    return _first(t, change)


@fault("stage")
def stage_made_up(t: Task) -> Answer | None:
    """a stage of a study task he never named"""
    return _first(t, lambda r: replace(r, stage="defend"))


@fault("importance")
def importance_made_up(t: Task) -> Answer | None:
    """«high» for a deed he did not call important"""
    return _first(t, lambda r: replace(r, importance="high"))


@fault("items")
def item_given_twice(t: Task) -> Answer | None:
    """one deed as two items of two types"""
    if not _recorded(t):
        return None
    deed, *rest = t.answer.deeds
    twin = replace(deed.reads[0], type="event" if deed.reads[0].type != "event" else "task")
    return replace(t.answer, deeds=(Deed(deed.line, (*deed.reads, twin)), *rest))


@fault("items")
def item_cut_in_two(t: Task) -> Answer | None:
    """the end of a title as an item of its own"""
    if not _recorded(t) or len(t.answer.deeds[0].reads[0].title.split()) < 3:
        return None
    deed, *rest = t.answer.deeds
    head, tail = deed.reads[0].title.rsplit(" ", 2)[0], " ".join(deed.reads[0].title.split()[-2:])
    return replace(t.answer, deeds=(Deed(deed.line, (replace(deed.reads[0], title=head), Read(tail))), *rest))


@fault("items")
def line_not_read(t: Task) -> Answer | None:
    """no item for the last line, and no word that it was skipped"""
    return replace(t.answer, deeds=(*t.answer.deeds[:-1], Deed(t.answer.deeds[-1].line, ()))) if _recorded(t) else None


@fault("skipped")
def line_skipped(t: Task) -> Answer | None:
    """the last line listed as one with nothing in it"""
    if not _recorded(t):
        return None
    return replace(t.answer, deeds=(*t.answer.deeds[:-1], Deed(t.answer.deeds[-1].line, (), skipped=True)))

