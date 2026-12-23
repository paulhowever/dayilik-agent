from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from planner.text.dates import (
    calendar_table,
    fmt_when,
    parse_date_input,
    parse_time_input,
    plan_day_date,
    roll_forward_if_past,
    weekday_index,
)
from planner.text.diff import diff_segments
from planner.text.glossary import is_glossary_message, parse_glossary
from planner.text.links import message_link
from planner.text.redact import CARD, CODE, ACCOUNT, redact
from planner.text.schedule import hhmm
from planner.text.segment import segment_message, utf16_ranges_to_py
from planner.topics import topic_role

MSK = ZoneInfo("Europe/Moscow")


# --- segmentation -------------------------------------------------------------

def test_slash_separated_line_gives_four_segments():
    segs = segment_message("рынок / почта (зайти / забрать) / починить лампу / купить скотч")
    assert [s.text for s in segs] == ["рынок", "почта (зайти / забрать)", "починить лампу", "купить скотч"]
    assert len({s.hash for s in segs}) == 4


def test_slash_without_spaces_and_urls_are_not_split():
    segs = segment_message("сдать 1/2 лабы https://t.me/c/1/2")
    assert len(segs) == 1


def test_weekly_plan_headers_set_day_context():
    text = "ПОНЕДЕЛЬНИК (тренировка)\n- лаба вычгем\nВТОРНИК\nсозвон 15:00\nРАЗОВЫЕ ДЕЛА:\nкупить скотч"
    segs = segment_message(text)
    by_text = {s.text: s for s in segs}
    assert by_text["тренировка"].day == 0
    assert by_text["лаба вычгем"].day == 0
    assert by_text["созвон 15:00"].day == 1
    assert by_text["РАЗОВЫЕ ДЕЛА:"].heading
    assert by_text["купить скотч"].day is None


def test_lowercase_day_word_in_sentence_is_not_a_header():
    segs = segment_message("пятница сдать лабу\nкупить молоко")
    assert segs[0].day is None and segs[1].day is None


def test_bullets_and_numbering_are_stripped():
    segs = segment_message("1. лаба\n- дз\n• кр")
    assert [s.text for s in segs] == ["лаба", "дз", "кр"]


def test_duplicate_lines_get_distinct_hashes():
    segs = segment_message("дз\nдз")
    assert segs[0].hash != segs[1].hash


def test_whole_mode_keeps_note_as_one_segment():
    segs = segment_message("идея: бот\nещё мысль", whole=True)
    assert len(segs) == 1


def test_strikethrough_marks_segment():
    text = "лаба\nдз"
    segs = segment_message(text, struck=[(0, 4)])
    assert segs[0].struck and not segs[1].struck


def test_utf16_offsets_with_emoji():
    text = "🔥 лаба\nдз"
    # "🔥" is 2 UTF-16 units; "дз" starts at python index 7, utf16 offset 8
    assert utf16_ranges_to_py(text, [(8, 2)]) == [(7, 9)]


# --- diff ---------------------------------------------------------------------

def test_diff_detects_changed_removed_added():
    old = segment_message("лаба 3 вычгем\nдз стата\nкупить скотч")
    new = segment_message("лаба 3 вычгем до пт\nкупить скотч\nсозвон в чт")
    d = diff_segments(old, new)
    assert [(o.text, n.text) for o, n in d.changed] == [("лаба 3 вычгем", "лаба 3 вычгем до пт")]
    assert [s.text for s in d.removed] == ["дз стата"]
    assert [s.text for s in d.added] == ["созвон в чт"]
    assert [o.text for o, _ in d.unchanged] == ["купить скотч"]


def test_diff_unchanged_message_is_empty():
    old = segment_message("a / b\nc")
    assert diff_segments(old, segment_message("a / b\nc")).is_empty


def test_diff_strikethrough_closes():
    old = segment_message("лаба\nдз")
    new = segment_message("лаба\nдз", struck=[(5, 7)])
    d = diff_segments(old, new)
    assert [o.text for o, _ in d.closed] == ["дз"]


def test_diff_moving_line_to_other_day_is_change():
    old = segment_message("ПОНЕДЕЛЬНИК\nлаба\nВТОРНИК")
    new = segment_message("ПОНЕДЕЛЬНИК\nВТОРНИК\nлаба")
    d = diff_segments(old, new)
    assert len(d.changed) == 1 and d.changed[0][1].day == 1


# --- dates --------------------------------------------------------------------

def test_fmt_when_all_day_and_timed():
    start = datetime(2026, 11, 9, tzinfo=MSK)
    assert fmt_when(start, None, True) == "пн, 9 нояб, весь день"
    s2 = datetime(2026, 10, 21, 14, 0, tzinfo=MSK)
    e2 = datetime(2026, 10, 21, 15, 30, tzinfo=MSK)
    assert fmt_when(s2, e2, False) == "ср, 21 окт, 14:00–15:30"
    assert fmt_when(None, None, False) == "без даты"


def test_plan_week_for_weekday_and_weekend_messages():
    # Friday 2026-10-16 -> current week; Sunday 2026-10-18 -> next week
    assert plan_day_date(0, date(2026, 10, 16)) == date(2026, 10, 12)
    assert plan_day_date(0, date(2026, 10, 18)) == date(2026, 10, 19)


def test_parse_time_input():
    assert parse_time_input("14:30") == parse_time_input("14.30")
    t = parse_time_input("14:30-16")
    assert t is not None and t.start == time(14, 30) and t.end == time(16, 0)
    assert parse_time_input("весь день").all_day
    assert parse_time_input("25:00") is None


def test_parse_date_input():
    today = date(2026, 10, 16)  # Friday
    assert parse_date_input("завтра", today) == date(2026, 10, 17)
    assert parse_date_input("9.11", today) == date(2026, 11, 9)
    assert parse_date_input("9 нояб", today) == date(2026, 11, 9)
    assert parse_date_input("5 янв", today) == date(2027, 1, 5)
    assert parse_date_input("пн", today) == date(2026, 10, 19)
    assert parse_date_input("+3", today) == date(2026, 10, 19)
    assert parse_date_input("ерунда", today) is None


def test_roll_forward_if_past_without_year():
    assert roll_forward_if_past(date(2026, 1, 5), date(2026, 10, 16), "кр 5 янв") == date(2027, 1, 5)
    assert roll_forward_if_past(date(2026, 1, 5), date(2026, 10, 16), "кр 5.01.2026") == date(2026, 1, 5)
    assert roll_forward_if_past(date(2026, 10, 12), date(2026, 10, 16), "пн") == date(2026, 10, 12)


def test_calendar_table_starts_with_weekday():
    assert calendar_table(date(2026, 10, 19), 2) == "пн 19.10.2026\nвт 20.10.2026"


# --- glossary, redaction, links, topics ------------------------------------------

def test_glossary_parse_and_detect():
    text = "вычгем = вычислительная геометрия\nстата = статистика"
    assert is_glossary_message(text)
    assert parse_glossary(text)["стата"] == "статистика"
    assert not is_glossary_message("лаба 3\nдз")


def test_redact_card_account_and_codes():
    text = "карта 4276 1600 0000 0005, счёт 40817810099910004312, код подтверждения: 482913"
    out = redact(text)
    assert CARD in out and ACCOUNT in out and CODE in out
    assert "482913" not in out and "4276" not in out
    assert redact("лаба 3 до 21.10") == "лаба 3 до 21.10"
    assert CODE in redact("123456 — ваш код для входа")
    assert CARD in redact("переведи на 4111111111111111")  # Luhn-valid, ungrouped


def test_redact_keeps_non_luhn_numbers():
    assert redact("заказ 1234567890123") == "заказ 1234567890123"


def test_message_link():
    assert message_link(-1001234567890, 55, 7) == "https://t.me/c/1234567890/7/55"
    assert message_link(-1001234567890, 55) == "https://t.me/c/1234567890/55"
    assert message_link(111, 5) is None and message_link(111, 5, 7) is None  # a private chat: no t.me/c link


def test_topic_roles():
    assert topic_role("itmo (study)") == "itmo"
    assert topic_role("check list") == "check_list"
    assert topic_role("ритм") == "rhythm"
    assert topic_role("General") == "general"


# --- text/ru.py -----------------------------------------------------------------

def test_plural_forms_and_sign():
    from planner.text.ru import plural, with_count
    forms = ("день", "дня", "дней")
    assert [plural(n, *forms) for n in (0, 1, 2, 4, 5, 11, 12, 14, 21, 22, 25, 111, 112)] == [
        "дней", "день", "дня", "дня", "дней", "дней", "дней", "дней", "день", "дня", "дней", "дней", "дней"]
    assert plural(-1, *forms) == "день" and plural(-3, *forms) == "дня"
    assert with_count(3, *forms) == "3 дня"


def test_clip_and_decimal():
    from planner.text.ru import clip, fmt_decimal
    assert clip("abcdef", 6) == "abcdef" and clip("abcdefg", 6) == "abcde…"
    assert clip("  привет   мир  ", 20, squash=True) == "привет мир"
    assert clip("abc def ghi", 8, squash=True) == "abc def…"
    assert clip("abcd efg", 5) == "abcd…" and clip("abc defg", 5, squash=True) == "abc…"
    assert fmt_decimal("1.5") == "1,5"


def test_weekday_index_knows_the_other_cases():
    for words, wd in ((("среды", "средам", "по средам", "ср."), 2), (("понедельника", "понедельникам"), 0),
                      (("вторника", "вторникам"), 1), (("четверга", "четвергам"), 3),
                      (("пятницы", "пятницам"), 4), (("субботы", "субботам"), 5),
                      (("воскресенья", "воскресеньям"), 6)):
        for word in words:
            assert weekday_index(word) == wd, word
    assert weekday_index("средний") is None and weekday_index("суббот") is None


def test_hhmm_reads_hours_and_minutes_and_refuses_the_rest():
    assert hhmm("15:30") == time(15, 30) and hhmm(" 8:05 ") == time(8, 5)
    for bad in ("15", "15:30:00", "aa:bb", None):
        with pytest.raises(ValueError):
            hhmm(bad)


def test_the_name_tables_agree():
    from planner.text.dates import (MONTH_IN, MONTH_LOWER, MONTH_NAMES, MONTH_OF, MONTH_SHORT, WEEKDAY_NAMES,
                                    WEEKDAY_SHORT, WEEKDAY_UPPER)

    assert WEEKDAY_UPPER == tuple(d.upper() for d in WEEKDAY_NAMES)
    assert [d[:2] for d in WEEKDAY_NAMES] == ["по", "вт", "ср", "че", "пя", "су", "во"] and len(WEEKDAY_SHORT) == 7
    assert len({len(t) for t in (MONTH_IN, MONTH_LOWER, MONTH_NAMES, MONTH_OF, MONTH_SHORT)}) == 1
    assert MONTH_LOWER[10] == "ноябрь" and MONTH_IN[9] == "октябре" and MONTH_OF[0] == "января"
