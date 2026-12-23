"""tidy: a list the model wrote in one line through «;» becomes lines; prose stays."""

from datetime import date, datetime, time

import pytest

from planner.text.answer import Numbered, render, run_on, tidy
from planner.text.html import to_html

RUN_ON = ("На неделе лабы: 3 нояб — базы данных (17:00–20:00, онлайн); 13 нояб дедлайн — лаба по химии 2; "
          "24 нояб дедлайн — лаба по рядам.")


def test_a_run_on_list_becomes_lines():
    assert tidy(RUN_ON) == ("На неделе лабы:\n"
                            "• 3 нояб — базы данных (17:00–20:00, онлайн)\n"
                            "• 13 нояб дедлайн — лаба по химии 2\n"
                            "• 24 нояб дедлайн — лаба по рядам")
    assert run_on(RUN_ON) and not run_on(tidy(RUN_ON))


def test_a_list_without_a_head_and_the_lines_around_it():
    text = "Вот что есть.\nдз вычгем до вт, 3 нояб; лаба 3 по python до чт; отчёт по физре до сб\nУдачи!"
    assert tidy(text) == ("Вот что есть.\n• дз вычгем до вт, 3 нояб\n• лаба 3 по python до чт\n• отчёт по физре до сб\n"
                          "Удачи!")


@pytest.mark.parametrize("prose", [
    "Успеешь, если начнёшь завтра; лабу лучше сдать в пн.",  # one «;»: two parts
    "Это сложно; много дел; но можно справиться, если не откладывать.",  # three parts, no dates
    "Пара в пн; потом подумай; и отдохни.",  # three parts, one date
    "Лаба 3 по вычгему — до субботы.",
    "",
])
def test_prose_stays_as_it_is(prose):
    assert tidy(prose) == prose
    assert not run_on(prose)


@pytest.mark.parametrize(("text", "lines"), [
    ("• стата до пн; python до вт; физра до ср", "• стата до пн\n• python до вт\n• физра до ср"),  # one bullet each
    ("  - стата до пн; python до вт; физра до ср", "  • стата до пн\n  • python до вт\n  • физра до ср"),
    ("стата 2 нояб; python 3 нояб; физра 4 нояб;", "• стата 2 нояб\n• python 3 нояб\n• физра 4 нояб"),
])
def test_a_bullet_or_a_trailing_semicolon_of_the_model(text, lines):
    assert tidy(text) == lines


def test_text_without_a_list_comes_back_as_it_was():
    assert tidy("Лаба до пн.\r\nУдачи!\n") == "Лаба до пн.\r\nУдачи!\n"


def test_line_breaks_are_kept():
    assert tidy("Завтра:\n• химия 10:00\n• физика 14:00") == "Завтра:\n• химия 10:00\n• физика 14:00"


def test_to_html_tidies_before_escaping():
    assert to_html("Дедлайны: дз <1> до пн; лаба до 12.11; отчёт к 18:00") == (
        "Дедлайны:\n• дз &lt;1&gt; до пн\n• лаба до 12.11\n• отчёт к 18:00")


# --- render: the model picks numbers, the code draws -----------------------------------------

def _clock():
    from tests.conftest import MSK, FixedClock

    return FixedClock(datetime(2026, 11, 1, 12, 0, tzinfo=MSK)), MSK  # Sunday 1 Nov


def _snapshot():
    clock, msk = _clock()
    from planner.models import Item, ItemStatus, ItemType

    def lesson(title, day, start, end, **meta):
        return Item(type=ItemType.EVENT, title=title, topic="itmo", status=ItemStatus.ACTIVE,
                    start_at=datetime.combine(day, start, tzinfo=msk), end_at=datetime.combine(day, end, tzinfo=msk),
                    meta={"schedule_key": "myitmo", **meta})

    def work(title, day=None):
        return Item(type=ItemType.DEADLINE if day else ItemType.TASK, title=title, topic="itmo",
                    status=ItemStatus.ACTIVE, all_day=True,
                    start_at=datetime.combine(day, time(), tzinfo=msk) if day else None)

    classes = {date(2026, 11, 2): [lesson("химия", date(2026, 11, 2), time(10), time(11, 30),
                                          place="ауд. 1204"),
                                   lesson("базы данных", date(2026, 11, 2), time(17), time(18, 30))],
               date(2026, 11, 4): [lesson("химия", date(2026, 11, 4), time(12), time(13, 30),
                                          link="https://ktalk.ru/x")]}
    items = [work("дз матан", date(2026, 11, 3)), work("лаба по химии 2", date(2026, 11, 13)),
             work("лаба по рядам", date(2026, 11, 24)), work("почитать про raft")]
    return clock, Numbered.build(clock, classes, items)


def test_the_snapshot_is_numbered_lines_with_kinds():
    _, numbered = _snapshot()
    assert numbered.text() == ("#1 пн, 2 нояб · 10:00–11:30 · химия · пара · ауд. 1204\n"
                               "#2 пн, 2 нояб · 17:00–18:30 · базы данных · пара\n"
                               "#3 ср, 4 нояб · 12:00–13:30 · химия · пара · https://ktalk.ru/x\n"
                               "#4 до вт, 3 нояб · дз матан · дедлайн\n"
                               "#5 до пт, 13 нояб · лаба по химии 2 · дедлайн\n"
                               "#6 до вт, 24 нояб · лаба по рядам · дедлайн\n"
                               "#7 без даты · почитать про raft · дело")


def test_mockup_1_open_labs():
    clock, numbered = _snapshot()
    assert render("Открытых лаб две, ближайшая через 12 дней.", [5, 6], numbered, clock, limit=6, more="/dd") == (
        "Открытых лаб две, ближайшая через 12 дней.\n\n"
        "<code>пт 13</code> лаба по химии 2\n"
        "<code>вт 24</code> лаба по рядам")


def test_mockup_2_classes_in_day_blocks():
    clock, numbered = _snapshot()
    assert render("Две пары на неделе.", [3, 1], numbered, clock, limit=6, more="/dd") == (
        "Две пары на неделе.\n\n"
        "🗓 <b>Завтра</b> · пн, 2 нояб\n"
        "<code>10:00–11:30</code> химия · ауд. 1204\n\n"
        "🗓 <b>ср, 4 нояб</b>\n"
        '<code>12:00–13:30</code> <a href="https://ktalk.ru/x">химия</a>')


def test_unknown_numbers_are_dropped_and_undated_only_when_picked():
    clock, numbered = _snapshot()
    assert render("Вот.", [4, 99, 0, -1, "x", True, 4], numbered, clock, limit=6, more="/dd") == (
        "Вот.\n\n<code>вт  3</code> дз матан <i>· через 2 дня</i>")
    assert render("", ["4", "#4"], numbered, clock, limit=6, more="/dd") == (
        "<code>вт  3</code> дз матан <i>· через 2 дня</i>")  # a model quoting its numbers
    assert "raft" not in render("Всё.", [1, 2, 3, 4, 5, 6], numbered, clock, limit=6, more="/dd")
    assert render("", [7], numbered, clock, limit=6, more="/dd") == "<b>Без даты</b>\nпочитать про raft"
    assert render("", [42], numbered, clock, limit=6, more="/dd") is None
    assert render("Не знаю <b>.", [], numbered, clock, limit=6, more="/dd") == "Не знаю &lt;b&gt;."


def test_past_the_limit_a_count_and_where_to_look():
    clock, numbered = _snapshot()
    text = render("Всё открытое.", [1, 2, 3, 4, 5, 6, 7], numbered, clock, limit=6, more="/dd")
    assert text.endswith("\n… и ещё 1 — /dd") and "raft" not in text
