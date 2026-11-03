"""What the parse prompt must tell GigaChat: the message's day and topic, an edit's own day, who it was forwarded
from, the glossary, and each segment with its plan day, heading and struck marks. Checked as facts, not as bytes:
the wording may change, these facts may not."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from planner.clock import FixedClock
from planner.models import IncomingMessage
from planner.services.parse import Parser
from planner.text.segment import Segment

MSK = ZoneInfo("Europe/Moscow")
CLOCK = FixedClock(datetime(2026, 10, 16, 12, 0, tzinfo=MSK))

def _parse_cases() -> list[str]:
    p = Parser(llm=None, glossary=None, clock=CLOCK)  # type: ignore[arg-type]
    segs = [Segment(0, "стату деф 19:00", "h0"), Segment(1, "лаба до пт", "h1", day=2),
            Segment(2, "ЗАГОЛОВОК:", "h2", heading=True), Segment(3, "старое", "h3", struck=True)]
    m1 = IncomingMessage(1, 1, None, datetime(2026, 10, 16, 9, 30, tzinfo=MSK), "x", topic="itmo")
    m2 = IncomingMessage(1, 2, None, datetime(2026, 10, 11, 23, 30, tzinfo=MSK), "x", topic=None,
                         edited_date=datetime(2026, 10, 18, 10, 5, tzinfo=MSK), forward_from="Аня")
    return [p.build_content(m1, segs, segs[:2], {"стат": "статистика"}), p.build_content(m2, segs, segs[:1], {})]


def test_the_prompt_names_the_day_the_topic_and_the_glossary():
    plain, _ = _parse_cases()
    assert plain.startswith("Дата и время сообщения: 2026-10-16 09:30, пт. Часовой пояс Europe/Moscow.")
    assert "Топик: itmo" in plain and "стат = статистика" in plain
    assert "пн 12.10.2026" in plain and "вс 15.11.2026" in plain  # the calendar the model counts days on


def test_each_segment_carries_its_plan_day_heading_and_struck_marks():
    plain, _ = _parse_cases()
    assert "[0] стату деф 19:00\n" in plain
    assert "[1] лаба до пт [день плана: ср 14.10.2026]" in plain
    assert "[2] ЗАГОЛОВОК: [заголовок]" in plain
    assert "[3] старое [зачёркнуто]" in plain  # an old pin's struck line is said, so the model never takes it
    assert plain.endswith("Разбери сегменты: 0, 1")  # only the asked ones, the rest is context


def test_an_edit_counts_days_from_its_writing_and_names_the_forward():
    _, edited = _parse_cases()
    assert edited.startswith("Дата и время сообщения: 2026-10-18 10:05, вс.")
    assert "Это правка сообщения, написанного 2026-10-11; дни плана считаются от этой даты." in edited
    assert "Переслано от: Аня" in edited
