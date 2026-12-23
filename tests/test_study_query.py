"""parse_study_query: the day, the subject and the kind of a study question."""

from datetime import date

import pytest

from planner.text.study_query import Query, parse_study_query
from tests.fakes import GLOSSARY

SUNDAY = date(2026, 11, 1)  # the day «/pairs 4 ноября» answered with today
STAT = "Математическая статистика (практика)"
SUBJECTS = [STAT, "Вычислительная геометрия (лекция)", "история музыки (лекция)", "Python"]
D = date


def q(text, today=SUNDAY, glossary=None):
    """The question as the owner asks it: the callers pass the glossary of the base."""
    return parse_study_query(text, today, SUBJECTS, {**GLOSSARY, **(glossary or {})})


@pytest.mark.parametrize(("text", "first", "last"), [
    ("4 ноября", D(2026, 11, 4), D(2026, 11, 4)),
    ("4 нояб", D(2026, 11, 4), D(2026, 11, 4)),
    ("4.11", D(2026, 11, 4), D(2026, 11, 4)),
    ("в чт", D(2026, 11, 5), D(2026, 11, 5)),
    ("четверг", D(2026, 11, 5), D(2026, 11, 5)),
    ("сегодня", SUNDAY, SUNDAY),
    ("завтра", D(2026, 11, 2), D(2026, 11, 2)),
    ("послезавтра", D(2026, 11, 3), D(2026, 11, 3)),
    ("через 3 дня", D(2026, 11, 4), D(2026, 11, 4)),
    ("4-го", D(2026, 11, 4), D(2026, 11, 4)),
    ("на 4", D(2026, 11, 4), D(2026, 11, 4)),
    ("4 числа", D(2026, 11, 4), D(2026, 11, 4)),
    ("1-го", SUNDAY, SUNDAY),
    ("к 4-му", D(2026, 11, 4), D(2026, 11, 4)),
    ("на 4-е", D(2026, 11, 4), D(2026, 11, 4)),
    ("через неделю", D(2026, 11, 8), D(2026, 11, 8)),
    ("31-го", D(2026, 12, 31), D(2026, 12, 31)),  # no 31 нояб: the next month that has one
    ("следующий вт", D(2026, 11, 3), D(2026, 11, 3)),
    ("в след вторник", D(2026, 11, 3), D(2026, 11, 3)),
    ("неделя", SUNDAY, D(2026, 11, 7)),  # as /pairs неделя: seven days from today
    ("на этой неделе", SUNDAY, SUNDAY),  # Sunday: the rest of this week is today
    ("эта неделя", SUNDAY, SUNDAY),
    ("на следующей неделе", D(2026, 11, 2), D(2026, 11, 8)),
    ("след неделя", D(2026, 11, 2), D(2026, 11, 8)),
    ("до пт", SUNDAY, D(2026, 11, 6)),
    ("до 4 ноября", SUNDAY, D(2026, 11, 4)),
])
def test_days(text, first, last):
    query = q(text)
    assert query.days == (first, last) and query.rest == ""


def test_a_week_from_a_wednesday():
    wed = D(2026, 10, 28)
    assert q("на этой неделе", wed).days == (wed, D(2026, 11, 1))
    assert q("следующий вт", wed).days == (D(2026, 11, 3), D(2026, 11, 3))
    assert q("4-го", D(2026, 10, 16)).days == (D(2026, 11, 4), D(2026, 11, 4))


@pytest.mark.parametrize(("text", "subject"), [
    ("стата", STAT),
    ("по стате", STAT),
    ("статистика", STAT),
    ("вычгем", "Вычислительная геометрия (лекция)"),  # the glossary seed: «вычгем = вычислительная геометрия»
    ("по вычгему", "Вычислительная геометрия (лекция)"),
    ("истмуз", "история музыки (лекция)"),
    ("история музыки", "история музыки (лекция)"),
    ("python", "Python"),
])
def test_subjects(text, subject):
    query = q(text)
    assert query.subject == subject and query.days is None and query.rest == ""


@pytest.mark.parametrize(("text", "expected"), [
    ("пары по стате в чт", Query((D(2026, 11, 5), D(2026, 11, 5)), STAT, "pairs", "")),
    ("когда сдавать лабу по вычгему?", Query(None, "Вычислительная геометрия (лекция)", "work", "")),
    ("что у нас завтра", Query((D(2026, 11, 2), D(2026, 11, 2)), None, None, "")),
    ("какие пары 4 ноября", Query((D(2026, 11, 4), D(2026, 11, 4)), None, "pairs", "")),
    ("дедлайны на следующей неделе", Query((D(2026, 11, 2), D(2026, 11, 8)), None, "work", "")),
    ("пары и дедлайны завтра", Query((D(2026, 11, 2), D(2026, 11, 2)), None, None, "")),  # both: no one kind
    ("а у нас завтра пара по стате или её отменили?",
     Query((D(2026, 11, 2), D(2026, 11, 2)), STAT, "pairs", "или её отменили")),
    ("лаба 3", Query(None, None, "work", "3")),  # a number after the work is its number, not a day
    ("на 2 пары меньше", Query(None, None, "pairs", "2 меньше")),  # a count of classes, not the 2nd
    ("когда рк по стате", Query(None, STAT, "work", "")),
    ("ерунда", Query(None, None, None, "ерунда")),
    ("", Query(None, None, None, "")),
])
def test_questions(text, expected):
    assert q(text) == expected


def test_only_glossary_words_that_name_a_subject_count():
    """«/glossary» is any line of the owner's: a word of his own that is no subject stays in rest, never a subject."""
    query = q("врач завтра", glossary={"врач": "стоматолог Петров", "матстат": "статистика"})
    assert query.subject is None and query.rest == "врач"
    assert q("матстат", glossary={"матстат": "статистика"}).subject == STAT


def test_a_question_reads_only_the_glossary_it_is_given():
    """A guest's base has no abbreviations of the owner: «вычгем» there names no subject (it stays in rest)."""
    query = parse_study_query("вычгем", SUNDAY, SUBJECTS, {})
    assert query.subject is None and query.rest == "вычгем"


def test_one_day():
    assert q("в чт").day == D(2026, 11, 5)
    assert q("неделя").day is None and q("стата").day is None



def test_cherez_two_weeks_is_not_the_day_after_tomorrow():
    today = D(2026, 10, 16)
    query = parse_study_query("через 2 недели", today, ["статистика"])
    assert query.days == (D(2026, 10, 30), D(2026, 10, 30)) and query.rest == ""


def test_a_time_is_not_a_day_of_the_month():
    query = q("пары к 10:00")
    assert query.days is None and "10:00" in query.rest


def test_a_short_abbreviation_of_his_glossary_is_a_subject():
    """«яз» is two letters, read only as his glossary's word; «по», «до» never are."""
    yaz = "Общее языкознание (лекция)"
    assert parse_study_query("яз", date(2026, 11, 1), [yaz], GLOSSARY).subject == yaz
    assert parse_study_query("по яз", date(2026, 11, 1), [yaz], GLOSSARY).subject == yaz
    assert parse_study_query("ой", date(2026, 11, 1), [yaz], GLOSSARY).subject is None
