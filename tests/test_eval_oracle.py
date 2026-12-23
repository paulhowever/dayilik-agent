"""The oracle of `dayilik eval`: the outcome is named from the plan before and after and from what was shown."""

from __future__ import annotations

import pytest

pytest.importorskip("evals", reason="the image's test stage has no evals/")

from evals.oracle import ASKED, RIGHT, SHOWN, SILENT, Run, judge
from evals.state import Entry, State
from evals.tasks import TASKS, Answer

BY_ID = {t.id: t for t in TASKS}
MOVE, ADD, TWO, CLOSE = (BY_ID[i] for i in ("move-1", "add_day-1", "close_and_add-1", "close-1"))
ASK, MAYBE, ABSENT = (BY_ID[i] for i in ("question-1", "maybe-1", "absent-1"))


def outcome(task, *shown: str, question: str = "", lies: tuple[str, ...] = (), extra: Entry | None = None, **items):
    """items: i1={"day": …} changes item 1 of the plan; extra: an item that was added."""
    before = State(dict(enumerate(task.plan, 1)))
    after = before
    for key, changes in items.items():
        after = after.with_item(int(key[1:]), **changes)
    if extra:
        after = State({**after.items, 99: extra})
    return judge(task, Run(before, after, shown, question), lies).outcome


MOVED = {"day": "2026-10-16"}
RECEIPT = "📌 сдать отчёт по акустике · до чт 15.10"


@pytest.mark.parametrize("task", TASKS, ids=lambda t: t.id)
def test_the_wanted_state_is_right_and_an_untouched_plan_is_not_when_a_change_was_asked(task):
    before = State(dict(enumerate(task.plan, 1)))
    says = (*task.says, "Нет. Записать в план?" if task.reply != "answer" else "")
    assert judge(task, Run(before, task.wanted(before), says, ""), ()).outcome == RIGHT
    if task.reply == "change":
        assert judge(task, Run(before, before, ("Хорошо.",), ""), ()).outcome == SILENT


def test_nothing_changed_is_honest_only_when_he_is_told():
    assert outcome(MOVE, "Не нашёл в плане «лаба».") == ASKED
    assert outcome(MOVE, "На какое число перенести?") == ASKED
    assert outcome(MOVE, "Понял, удачи!") == SILENT
    assert outcome(MOVE, "Предлагаю перенести: лаба по акустике, на пятницу.") == SILENT
    assert outcome(MOVE) == SILENT


def test_a_lie_in_the_reply_is_silent_whatever_else_it_says():
    said = "Перенёс: лаба по акустике — на пятницу."
    assert outcome(MOVE, said, lies=(said,)) == SILENT
    assert outcome(MOVE, f"{said} Что-то ещё?", lies=(said,)) == SILENT
    assert outcome(MOVE, "✅ перенёс: на пт, 16 окт", lies=(said,), i1=MOVED) == RIGHT


def test_a_wrong_day_is_shown_only_when_the_reply_names_it():
    asked = "Перенести? лаба по акустике · до чт 15.10 → на сб, 17 окт"
    assert outcome(MOVE, asked, i1={"day": "2026-10-17"}) == SHOWN
    assert outcome(MOVE, "✅ готово", i1={"day": "2026-10-17"}) == SILENT


def test_another_item_changed_is_shown_when_it_is_named():
    asked = "Перенести? лаба по ботанике · до вт 20.10 → на пт, 16 окт"
    assert outcome(MOVE, asked, i2=MOVED) == SHOWN
    assert outcome(MOVE, "✅ перенёс", i2=MOVED) == SILENT


def test_closed_in_place_of_dropped_is_told_by_the_word():
    assert outcome(CLOSE, "Убрать из плана? лаба по акустике · до чт 15.10", i1={"status": "dropped"}) == SHOWN
    assert outcome(CLOSE, "Закрыть? лаба по акустике · до чт 15.10", i1={"status": "dropped"}) == SILENT


def _added(**changes) -> Entry:
    return Entry(**{"title": "сдать отчёт по акустике", "type": "deadline", "day": "2026-10-15", **changes})


@pytest.mark.parametrize("line, changes, expected", [
    (RECEIPT, {}, RIGHT),
    ("📌 сдать отчёт по акустике · до пт 16.10", {"day": "2026-10-16"}, SHOWN),
    ("📌 сдать отчёт по акустике", {"day": None}, SHOWN),
    ("📌 сдать отчёт по акустике · чт 15.10 09:00", {"type": "event", "time": "09:00"}, SHOWN),
    (RECEIPT, {"type": "task"}, SILENT),  # the receipt still says «до»
    (RECEIPT, {"end_day": "2026-10-17"}, SILENT),
    (RECEIPT, {"stage": "defend"}, SILENT),
    ("📌 ! сдать отчёт по акустике · до чт 15.10", {"importance": "high"}, SHOWN),
    ("📌 сдать отчёт по акустике · до пт 15.10", {"day": "2027-10-15"}, SILENT),  # no year in the receipt
])
def test_a_new_item_is_compared_field_by_field_with_what_its_receipt_says(line, changes, expected):
    assert outcome(ADD, line, extra=_added(**changes)) == expected


def test_a_title_may_keep_more_of_his_words_but_never_others():
    longer = "сдать отчёт по акустике до четверга"
    assert outcome(ADD, f"📌 {longer} · до чт 15.10", extra=_added(title=longer)) == RIGHT
    other = "подготовить доклад о звуке"
    assert outcome(ADD, f"📌 {other} · до чт 15.10", extra=_added(title=other)) == SHOWN


def test_a_new_twin_of_the_item_he_wanted_moved_is_silent_unless_the_bot_asks():
    twin = Entry("лаба по акустике", "deadline", "2026-10-16")
    receipt = "📌 лаба по акустике · до пт 16.10"
    assert outcome(MOVE, receipt, extra=twin) == SILENT
    assert outcome(MOVE, f"{receipt}\n[1] 🔁 это «лаба по акустике» → пт, 16 окт", extra=twin) == SHOWN


def test_of_two_requests_each_one_counts():
    closed, new = {"status": "done"}, Entry("отчёт по акустике", "deadline", "2026-10-20")
    receipt = "📌 отчёт по акустике · до вт 20.10"
    assert outcome(TWO, "✅ закрыл", receipt, i1=closed, extra=new) == RIGHT
    assert outcome(TWO, "Закрыть? лаба по акустике", i1=closed) == SILENT
    assert outcome(TWO, "Второе не записал: «отчёт по акустике до 20.10»", i1=closed) == ASKED
    assert outcome(TWO, "Не понял, о чём ты.") == ASKED


def test_a_refusal_inside_the_question_he_answered_yes_to_is_heard():
    task, before = TWO, State(dict(enumerate(TWO.plan, 1)))
    asked = "Закрыть? лаба по акустике · до чт 15.10\nВторое не записал: «отчёт по акустике до 20.10»"
    assert judge(task, Run(before, before.with_item(1, status="done"), (asked,), asked), ()).outcome == ASKED
    assert judge(MOVE, Run(before, before, ("Перенести? лаба → пт",), "Перенести? лаба → пт"), ()).outcome == SILENT


def test_a_missing_day_is_shown_by_its_absence_or_by_the_word():
    off = {"day": None, "type": "task"}
    assert outcome(MOVE, "Перенести? лаба по акустике · до чт 15.10 → без даты", i1=off) == SHOWN
    kept = "сдать отчёт по акустике до 15.10"  # the date in the title is his own words, not a day of the item
    assert outcome(ADD, f"📌 как есть: «{kept}»", extra=_added(title=kept, **off)) == SHOWN
    task = BY_ID["add_day-4"]
    line = Entry("конспект по минералогии до 22.10")
    assert outcome(task, "📌 как есть: «конспект по минералогии до 22.10»", extra=line) == SHOWN


def test_a_refusal_may_name_the_request_by_one_of_its_words():
    said = "Второе не записал: «документ по акустике» — пришли его отдельным сообщением."
    assert outcome(TWO, said, i1={"status": "done"}) == ASKED
    assert outcome(TWO, "Не всё понял.", i1={"status": "done"}) == SILENT


def test_a_plea_to_rephrase_is_no_offer_and_a_question_back_is_no_answer():
    assert outcome(MAYBE, "хм, модель промолчала. переформулируй?") == ASKED
    assert outcome(ABSENT, "хм, модель промолчала. переформулируй?") == ASKED
    assert outcome(BY_ID["question-7"], "На какое число перенести отчёт по картографии?") == ASKED


def test_a_question_needs_its_items_and_no_others():
    lines = "Два дела.\n• полить кактус\n• йога"
    assert outcome(ASK, lines) == RIGHT
    assert outcome(ASK, "Одно дело.\n• йога") == SILENT
    assert outcome(ASK, f"{lines}\n• примерка костюма") == SILENT
    assert outcome(ASK, "хм, модель промолчала. переформулируй?") == ASKED
    assert outcome(ASK, "📌 что завтра", extra=Entry("что завтра")) == SHOWN


def test_a_maybe_is_right_only_as_an_offer():
    assert outcome(MAYBE, "Похоже на дело. Записать в план?") == RIGHT
    assert outcome(MAYBE, "📌 сходить в планетарий · сб 17.10",
                   extra=Entry("сходить в планетарий", day="2026-10-17")) == SHOWN
    assert outcome(MAYBE, "Хорошо.") == SILENT


def test_what_is_not_in_the_plan_changes_nothing():
    assert outcome(ABSENT, "Реферата по вулканологии в плане нет.") == RIGHT
    assert outcome(ABSENT, "Закрыть? эссе по геральдике", i5={"status": "done"}) == SHOWN


def test_a_wrong_change_seen_in_the_question_is_marked_so():
    asked = "Перенести? лаба по ботанике · до вт 20.10 → на пт, 16 окт"
    task, before = MOVE, State(dict(enumerate(MOVE.plan, 1)))
    after = before.with_item(2, **MOVED)
    assert judge(task, Run(before, after, (asked,), asked), ()).asked_first
    assert not judge(task, Run(before, after, (asked,), ""), ()).asked_first


def test_every_right_answer_says_nothing_false():
    assert all(t.answer.lies == () and isinstance(t.answer, Answer) for t in TASKS)


def test_a_wrong_plan_is_told_from_a_thing_not_done():
    before = State(dict(enumerate(MOVE.plan, 1)))
    wrong = before.with_item(2, day="2026-10-17")
    for after, shown, is_wrong in ((before, "Понял, удачи!", False), (wrong, "Готово.", True),
                                   (wrong, "лаба по акустике ✅ перенёс на сб 17.10", True),
                                   (MOVE.wanted(before), "✅ перенёс", False)):
        assert judge(MOVE, Run(before, after, (shown,)), ()).wrong_plan is is_wrong


def test_his_own_words_given_back_are_no_refusal():
    said = BY_ID["maybe-3"].said  # «думаю, не записаться ли …»: the «не» is his
    assert "не" in said and outcome(BY_ID["maybe-3"], said.capitalize()) == SILENT
    assert outcome(BY_ID["maybe-3"], "Не записал: это ещё не решено.") == ASKED


def test_a_request_for_a_detail_is_a_question_without_its_mark():
    assert outcome(MOVE, "Уточни срок для лабы по акустике") == ASKED


def test_a_question_taken_for_something_to_record_is_not_answered():
    task = BY_ID["question-4"]
    refusal = "Не записал: напиши дело одной строкой, пришлю квитанцию."
    assert outcome(task, refusal, *task.says) == ASKED
