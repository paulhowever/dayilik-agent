"""What a guard must leave alone: the model was right, or its mistake is better seen than hidden."""

from __future__ import annotations

from datetime import date, time

import pytest

from planner import guards
from planner.models import ItemType
from planner.services import assistant

MONDAY = date(2026, 10, 12)


@pytest.mark.parametrize("answer", ["Экскурсии в плане нет: наверное, ты её уже убрал.",
                                    "Клк нет, вчера ты его закрыл.", "Похоже, ты сам это удалил."])
def test_what_he_did_himself_is_no_claim_of_the_bot(answer):
    assert not assistant.claims_deed(answer, "убери экскурсию")


@pytest.mark.parametrize("answer", ["Ты просил, я убрал.", "Как ты просил, убрал.", "Убрал её, ты же просил."])
def test_a_deed_done_on_his_word_is_still_the_bot_s_claim(answer):
    assert assistant.claims_deed(answer, "убери экскурсию")


@pytest.mark.parametrize("line, at", [
    ("завтра в десять утра встреча с переводчиком", time(10)), ("в пятницу к десяти к врачу", time(10)),
    ("в семь вечера экскурсия", time(19)), ("в три созвон", time(15)), ("завтра в час дня обед", time(13)),
    ("в двенадцать ночи поезд", time(0)),
])
def test_an_hour_he_said_in_words_is_his_even_at_the_minute_of_sending(line, at):
    assert guards.sending_time(at, at, line) == at


@pytest.mark.parametrize("line, at", [
    ("завтра зайти в два магазина", time(14)), ("поделить доклад на три части", time(15)),
    ("завтра сдать эссе на пять", time(17)), ("в час пик не ехать", time(13)), ("разложить в четыре коробки", time(16)),
    ("подойти с двух сторон", time(14)), ("завтра выгулять собак в пять кругов", time(17)),
])
def test_a_count_or_a_mark_is_no_hour(line, at):
    assert guards.sending_time(at, at, line) is None


@pytest.mark.parametrize("line, at", [
    ("завтра в два", time(14)), ("завтра в пять забрать ключи", time(17)), ("занят с двух до пяти", time(14)),
    ("ужин к семи, купить сыр", time(19)), ("приём в три часа", time(15)), ("запись на пять вечера", time(17)),
])
def test_an_hour_in_words_is_known_by_what_follows_it(line, at):
    assert guards.sending_time(at, at, line) == at


@pytest.mark.parametrize("line", ["завтра купить десять яиц", "сдать пять лаб", "в семь утра пробежка", "купить хлеб"])
def test_a_number_that_is_no_such_hour_does_not_keep_the_minute_of_sending(line):
    assert guards.sending_time(time(10), time(10), line) is None


@pytest.mark.parametrize("line, title, timed, kind", [
    ("созвон с архитектором завтра в 12:00", "созвон с архитектором", True, ItemType.EVENT),
    ("в пятницу в полдень забрать торт", "забрать торт", True, ItemType.TASK),
    ("лаба по акустике до четверга", "лаба по акустике", False, ItemType.TASK),
    ("дд по курсачу 28.10", "дд по курсачу", False, ItemType.DEADLINE),
    # an hour makes no meeting of a thing to hand in, do or buy; «к» and «до» before it are its term
    ("конспект по акустике завтра к 18:00", "конспект по акустике", True, ItemType.DEADLINE),
    ("доклад завтра до 18", "доклад", True, ItemType.DEADLINE),
    ("лампочки завтра в 18:00", "лампочки", True, ItemType.TASK),
    ("договор завтра с 10 до 18", "договор", True, ItemType.TASK),  # a span has no term in it
    ("смена завтра с десяти до 18:00", "смена", True, ItemType.TASK),
    ("отчёт о встрече завтра в 18:00", "отчёт о встрече", True, ItemType.TASK),
    ("билеты на концерт завтра в 18:00", "билеты на концерт", True, ItemType.TASK),
    ("завтра в 18:00 общее собрание", "общее собрание", True, ItemType.EVENT),
    ("к врачу завтра в 9:30", "к врачу", True, ItemType.EVENT),
])
def test_a_note_in_the_plan_becomes_what_the_line_says(line, title, timed, kind):
    assert guards.type_he_said(ItemType.NOTE, line, title, dated=True, timed=timed) == kind


@pytest.mark.parametrize("line, wrong, right", [
    ("в пятницу полить фикус", date(2025, 10, 16), date(2026, 10, 16)),
    ("завтра забрать посылку", date(2025, 10, 13), date(2026, 10, 13)),
    ("сдать отчёт до четверга", date(2025, 10, 15), date(2026, 10, 15)),
])
def test_last_year_s_date_of_a_named_day_is_turned_to_this_year_not_dropped(line, wrong, right):
    assert guards.last_year(guards.writing_day(wrong, MONDAY, line), MONDAY, line) == right


FRIDAY = date(2026, 10, 16)


@pytest.mark.parametrize("sent, line, wrong, right", [
    # last year's Friday is this year's Saturday: his weekday wins over the number
    (FRIDAY, "в пятницу сдать отчёт", date(2025, 10, 17), date(2026, 10, 23)),
    (MONDAY, "в пятницу полить фикус", date(2025, 10, 17), FRIDAY),
    (MONDAY, "сдать отчёт до четверга", date(2025, 10, 16), date(2026, 10, 15)),
    (date(2028, 2, 28), "завтра сдать отчёт", date(2027, 3, 1), date(2028, 2, 29)),
    # two days in one line: which is the deed's is not known
    (MONDAY, "в пятницу или в субботу полить фикус", date(2025, 10, 17), None),
    (MONDAY, "в среду или в четверг полить фикус", date(2025, 10, 17), None),
    (FRIDAY, "к понедельнику дочитать статью, обсудим в среду", date(2025, 10, 19), None),
    (FRIDAY, "к пятнице дочитать статью", date(2025, 10, 17), date(2026, 10, 23)),
    (FRIDAY, "завтра, в субботу, полить фикус", date(2025, 10, 17), date(2026, 10, 17)),  # one day in two words
    (MONDAY, "на следующей неделе в пятницу полить фикус", date(2025, 10, 24), None),
    # a day gone by has no place in the future
    (FRIDAY, "в прошлую пятницу сдал отчёт", date(2025, 10, 24), None),
    (FRIDAY, "в пятницу сдал отчёт", date(2025, 10, 17), None),
    (date(2027, 1, 1), "вчера сдал отчёт", date(2025, 12, 31), None),
    (FRIDAY, "позавчера была встреча", date(2025, 10, 20), None),
    # a date he wrote himself is his whatever the weekday
    (FRIDAY, "кр 5 янв", date(2026, 1, 5), date(2027, 1, 5)),
])
def test_a_year_put_right_keeps_the_day_he_named(sent, line, wrong, right):
    assert guards.last_year(guards.writing_day(wrong, sent, line), sent, line) == right


@pytest.mark.parametrize("line, day", [("полить фикус", date(2025, 10, 16)),
                                       ("в пятницу сдать отчёт", date(2026, 9, 25)),
                                       ("завтра к врачу", date(2026, 8, 3))])
def test_a_day_the_line_does_not_name_or_long_gone_is_still_no_day(line, day):
    assert guards.writing_day(day, MONDAY, line) is None


@pytest.mark.parametrize("answer", ["Сначала сдай эссе, потом решим.", "Осталась одна лаба.", "Финал в субботу.",
                                    "Начала семестра ещё нет в расписании.", "Вокзал далеко, выезжай раньше.",
                                    "Появилась пара в среду.", "Посмотрел: йога в среду."])
def test_a_word_that_only_ends_like_a_verb_of_change_is_no_claim(answer):
    assert not assistant.claims_deed(answer, "убери йогу")
