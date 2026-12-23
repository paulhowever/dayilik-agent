"""A plain deed for a named day («щас позвонить маме», «седня отправить отчёт декану») is news, not a «maybe»:
the model tends to hedge on these, and then nothing is written."""

import pytest

from planner.text import deeds


@pytest.mark.parametrize("text", ["щас позвонить маме", "седня отправить отчёт декану", "завтра в 9 купить молоко",
                                  "Сёдня до конца дня сдать лабу", "в пт вечером постирать", "19.12 забрать посылку"])
def test_a_plain_deed_for_a_named_day(text):
    assert deeds.deed_for_a_day(text)


@pytest.mark.parametrize("text", ["кроссовки бы новые", "позвонить маме", "щас позвонить маме?", "завтра опять пары",
                                  "завтра дождь", "может быть завтра", "сегодня есть пара",
                                  "мама просила позвонить завтра", "завтра быть в 9"])
def test_no_plain_deed_without_a_day_an_infinitive_first_or_with_a_question(text):
    assert not deeds.deed_for_a_day(text)
