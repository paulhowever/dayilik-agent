"""scripts/eval_parse.score: an honest measure — each expected card matched once, extra cards are errors."""

import json

from scripts.eval_parse import score


def card(title, type_="task", date=None, time=None):
    return {"title": title, "type": type_, "date": date, "time": time}


def test_each_expected_card_is_matched_once():
    cards = [card("тренировка", "event", "2026-01-05"), card("тренировка", "event", "2026-01-07")]
    expected = [{"title": "тренировка", "date": "2026-01-07"}, {"title": "тренировка", "date": "2026-01-05"}]
    s = score(expected, cards)
    assert (s.ok, s.extra, s.strict) == (2, 0, True)


def test_two_expected_cannot_share_one_card():
    s = score([{"title": "зал"}, {"title": "зал"}], [card("зал")])
    assert (s.ok, s.strict) == (1, False)
    assert any("нет карточки" in n for n in s.notes)


def test_extra_cards_are_errors():
    s = score([{"title": "купить хлеб"}], [card("купить хлеб"), card("+ молоко", "note")])
    assert (s.ok, s.extra, s.strict) == (1, 1, False)
    assert any("лишняя" in n and "молоко" in n for n in s.notes)


def test_nothing_expected_and_nothing_parsed_is_strict():
    assert score([], []).strict
    assert not score([], [card("ответь")]).strict


def test_a_wrong_field_is_named():
    s = score([{"title": "лаба", "type": "deadline"}], [card("лаба", "task")])
    assert (s.ok, s.strict) == (0, False)
    assert s.notes == ["«лаба»: type task ≠ deadline"]


YAZ, STAT = "Общее языкознание", "Математическая статистика"


def test_the_subject_is_strict_his_my_itmo_name_or_none():
    """«стата» is no subject of his list, null where one was expected is wrong."""
    cards = [{**card("дз 2", "deadline"), "subject": YAZ}, {**card("стату деф"), "subject": "стата"},
             {**card("клк"), "subject": None}]
    expected = [{"title": "дз 2", "subject": YAZ}, {"title": "стату деф", "subject": STAT}, {"title": "клк"}]
    s = score(expected, cards)
    assert (s.ok, s.subjects, s.strict) == (2, (1, 2), False)
    assert s.notes == [f"«стату деф»: subject стата ≠ {STAT}"]
    assert score([{"title": "лаба", "subject": STAT}], []).subjects == (0, 1)  # no card: not right


async def test_the_parse_gets_his_subjects_from_a_file(tmp_path):
    from planner.db import Database
    from planner.services.parse import SUBJECTS_STATE
    from scripts.eval_parse import his_subjects

    path = tmp_path / "subjects.json"
    path.write_text(json.dumps({YAZ: ["umlaut"], STAT: []}, ensure_ascii=False), encoding="utf-8")
    db = Database(":memory:")
    await db.connect()
    try:
        kv = await his_subjects(db, path)
        assert kv is not None and await kv.get(SUBJECTS_STATE) == {YAZ: ["umlaut"], STAT: []}
        assert await his_subjects(db, None) is None
    finally:
        await db.close()
