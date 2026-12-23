"""What the parse makes of a plan message: no card for a line that is not a deed, no day it did not name.

Extra cards come from: a line that is only a time, a captioned link under a meeting, a one-line fragment or request
to the bot, a remark to the bot, the bot's own pasted text; a deed without a date given the date of the message; a
subject label or an emoji heading taken as items; «дд», which is no term."""

import pytest

from planner.models import ItemType
from planner.text.deeds import user_words_title
from planner.text.segment import segment_message
from tests.fakes import make_env, make_msg

TODAY = "2026-10-16"  # make_msg: пт, 16 окт 11:00


@pytest.fixture
async def env(db, clock, tmp_path):
    return await make_env(db, clock, data_dir=str(tmp_path))


async def _parse(env, text, topic="summary"):
    msg = make_msg(text, topic=topic)
    segs = segment_message(text)
    return (await env.ctx.parser.parse(msg, segs, segs)).drafts


def _parse_calls(env):
    return [c for c in env.llm.calls if c[0] == "parse"]


# --- #7: lines that are not deeds -------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["19:00", "в 18:30", "12.11", "—"])
async def test_a_line_of_only_a_time_or_date_is_no_card(env, text):
    assert await _parse(env, text) == []
    assert _parse_calls(env) == []


async def test_a_link_under_a_meeting_is_its_link_not_a_card(env):
    env.llm.rules["Встреча"] = {"type": "event", "date": "2026-10-20", "start_time": "18:00",
                                "title": "Встреча по практике"}
    env.llm.rules["Ссылка"] = {"type": "note"}
    drafts = await _parse(env, "Встреча по практике 20 октября в 18:00.\nСсылка на подключение: "
                               "https://meet.example.org/abc.")
    (d,) = drafts
    assert d.item.type == ItemType.EVENT and d.item.meta["url"] == "https://meet.example.org/abc"


async def test_a_bare_link_alone_is_still_kept(env):
    """Nothing to hang it on: the link itself is what he wanted to keep."""
    assert len(await _parse(env, "https://example.org/doc")) == 1


async def test_a_tail_and_the_request_are_not_cards_of_their_own(env):
    env.llm.rules["шкаф"] = [{"title": "разобрать шкаф"}, {"title": "+ балкон", "type": "note"},
                               {"title": "закинь таску"}]
    (d,) = await _parse(env, "закинь таску, разобрать шкаф + балкон")
    assert d.item.title == "разобрать шкаф + балкон" and d.item.type == ItemType.TASK


@pytest.mark.parametrize(("topic", "first"), [("me", {"type": "note"}), ("summary", {})])
async def test_dd_cut_from_a_line_is_the_deed_s_term_not_a_deed(env, topic, first):
    """«отменить подписку, дд завтра вечером»: «дд» is the line's term, not a deed of its own — one deadline
    «отменить подписку» on that day, no undated note and no card «дд»."""
    env.llm.rules["отменить"] = [{"title": "отменить подписку", **first},
                                 {"title": "дд", "type": "task", "date": "2026-10-17"}]
    (d,) = await _parse(env, "отменить подписку, дд завтра вечером", topic=topic)
    assert (d.item.title, d.item.type) == ("отменить подписку", ItemType.DEADLINE)
    assert d.item.start_at is not None and d.item.start_at.date().isoformat() == "2026-10-17"


async def test_a_day_word_piece_without_dd_stays_words_of_the_deed(env):
    """«план на завтра» cut off «сходить на почту» is no term — the deed keeps its words and no day."""
    env.llm.rules["сходить"] = [{"title": "сходить на почту"}, {"title": "план на завтра", "date": "2026-10-17"}]
    (d,) = await _parse(env, "сходить на почту, план на завтра")
    assert d.item.title == "сходить на почту + план на завтра" and d.item.start_at is None


async def test_a_line_that_is_only_dd_keeps_its_one_card(env):
    """Nothing else in the line: the line keeps its first card (as for «+ балкон» alone)."""
    env.llm.rules["дд"] = {"title": "дд", "date": "2026-10-17"}
    assert len(await _parse(env, "дд завтра")) == 1


@pytest.mark.parametrize("text", [
    "ты не поправил сообщение",
    "ты видишь, что я поменял план?",
    "ответь",
    "Скажи, что у меня завтра?",
])
async def test_a_remark_to_the_bot_is_no_card(env, text):
    assert await _parse(env, text) == []
    assert _parse_calls(env) == []


async def test_a_deed_with_a_question_mark_is_still_parsed(env):
    assert len(await _parse(env, "купить зарядку?")) == 1


async def test_the_bots_own_lines_pasted_back_are_no_cards(env):
    text = ("🎓 Учёба\n• матан: кр по рядам · вт, 20 окт\n• лаба 2 · чт, 22 окт\n• дз по сетям · до пн, 26 окт\n\n"
            "в этом списке нет одной задачи")
    assert await _parse(env, text) == []
    assert _parse_calls(env) == []


# --- no invented day, labels are context, the type the message names ----------------------------------------------

async def test_an_undated_deed_does_not_get_the_messages_day(env):
    env.llm.rules["теорию"] = {"date": TODAY}
    (d,) = await _parse(env, "почитать теорию по сетям")
    assert d.item.start_at is None


@pytest.mark.parametrize("text", ["позвонить в банк сегодня", "позвонить в банк вечером", "стрижка в 15:00"])
async def test_a_day_or_time_he_named_keeps_today(env, text):
    env.llm.rules[text[:8]] = {"date": TODAY, "start_time": "15:00" if "15" in text else None}
    (d,) = await _parse(env, text)
    assert d.item.start_at is not None and d.item.start_at.date().isoformat() == TODAY


async def test_a_plan_day_header_still_dates_its_lines(env):
    (d,) = await _parse(env, "ПЯТНИЦА\nсправка - занести")
    assert d.item.start_at is not None and d.item.start_at.date().isoformat() == TODAY


def test_an_emoji_heading_is_a_heading():
    head, line = segment_message("🎓 Учёба\nлаба 2 до пт")
    assert head.heading and not line.heading


@pytest.mark.parametrize("text", ["дз по сетям - дд 18 ноября", "лаба 3 дедлайн 18.11"])
async def test_dd_is_a_deadline(env, text):
    env.llm.rules[text[:5]] = {"type": "task", "date": "2026-11-18"}
    (d,) = await _parse(env, text, topic="itmo")
    assert d.item.type == ItemType.DEADLINE


async def test_asked_for_a_task_is_a_task(env):
    env.llm.rules["стрижка"] = {"type": "event", "date": TODAY, "title": "стрижка"}
    (d,) = await _parse(env, "стрижка, поставь таску на сегодня")
    assert d.item.type == ItemType.TASK and d.item.start_at.date().isoformat() == TODAY


async def test_the_title_never_loses_the_lines_first_words(env):
    """«дача (полить грядки + забрать ключи)»: a title keeps the deed's name, not only the brackets."""
    env.llm.rules["дача"] = {"title": "полить грядки + забрать ключи"}
    (d,) = await _parse(env, "дача (полить грядки + забрать ключи)")
    assert d.item.title.startswith("дача")


@pytest.mark.parametrize(("text", "title"), [
    ("12 ноября нормативы", "нормативы"),
    ("закинь таску, купить лампу", "купить лампу"),
    ("матан: кр по рядам · вт, 20 окт", "кр по рядам"),
])
async def test_the_title_may_drop_a_date_the_request_or_a_subject_label(env, text, title):
    env.llm.rules[text[:4]] = {"title": title}
    (d,) = await _parse(env, text, topic="itmo")
    assert d.item.title == title


async def test_an_undated_line_in_a_plan_topic_is_a_task_not_a_note(env):
    env.llm.rules["отпуск"] = {"type": "note"}
    (d,) = await _parse(env, "отпуск (+ выбрать даты)")
    assert d.item.type == ItemType.TASK


async def test_one_line_is_one_item_whatever_types_the_model_tried(env):
    env.llm.rules["пр по рядам"] = [{"type": "event", "date": "2026-11-19"}, {"type": "deadline", "date": "2026-11-19"}]
    drafts = await _parse(env, "19 ноября - пр по рядам (+ сдать дз)", topic="itmo")
    assert [d.item.type for d in drafts] == [ItemType.EVENT]


async def test_a_bracketed_addition_is_part_of_the_deed(env):
    env.llm.rules["паспорт"] = [{"title": "паспорт", "date": "2026-11-20"},
                                {"title": "сделать фото", "date": "2026-11-20"}]
    (d,) = await _parse(env, "20 ноября - паспорт (+сделать фото)")
    assert d.item.title == "паспорт + сделать фото"


# --- the rules above never cost a line its card ---------------------------------------------------------------

async def test_a_you_inside_a_long_plan_does_not_drop_the_plan(env):
    drafts = await _parse(env, "купить хлеб\nсказать Ане, что ты придёшь\nлаба 3 до пт\nпокажи врачу анализы")
    assert len(drafts) == 4


@pytest.mark.parametrize("text", ["💊 купить таблетки", "🎂 др Коли"])
def test_an_emoji_before_a_deed_is_no_heading(text):
    (seg,) = segment_message(text)
    assert not seg.heading


async def test_a_note_under_a_day_header_in_a_note_topic_stays_a_note(env):
    env.llm.rules["идея"] = {"type": "note", "date": TODAY, "start_time": "15:00"}
    (d,) = await _parse(env, "ПЯТНИЦА\nидея: бот для зала к 15:00", topic="me")
    assert d.item.type == ItemType.NOTE


async def test_a_dropped_addition_stays_in_the_title(env):
    env.llm.rules["паспорт"] = [{"title": "паспорт"}, {"title": "сделать фото"}]
    (d,) = await _parse(env, "паспорт (+сделать фото)")
    assert "сделать фото" in d.item.title


async def test_a_time_in_a_day_header_is_still_that_days_card(env):
    assert len(await _parse(env, "ВТОРНИК (18:00)")) == 1


async def test_do_the_problems_keeps_the_models_deadline(env):
    env.llm.rules["задачи"] = {"type": "deadline", "date": "2026-10-23"}
    (d,) = await _parse(env, "сделай задачи 1-5 до пт", topic="itmo")
    assert d.item.type == ItemType.DEADLINE


# --- date words in titles, «на этой неделе», emoji under a day, short day headers ----------------------------------

@pytest.mark.parametrize(("line", "title"), [
    ("в пятницу сдать лабу", "сдать лабу"),
    ("во вторник сдать лабу", "сдать лабу"),
    ("послезавтра сдать лабу", "сдать лабу"),
    ("вечером позвонить маме", "позвонить маме"),
    ("к вечеру позвонить маме", "позвонить маме"),
    ("в пт сдать лабу", "сдать лабу"),
])
def test_the_title_may_drop_day_words(line, title):
    assert user_words_title(title, line) == title


async def test_the_title_drops_a_weekday_through_the_parser(env):
    env.llm.rules["лабу"] = {"type": "task", "date": "2026-10-23", "title": "сдать лабу"}
    (d,) = await _parse(env, "в пятницу сдать лабу")
    assert d.item.title == "сдать лабу"


async def test_this_week_is_not_today(env):
    env.llm.rules["статью"] = {"type": "task", "date": TODAY, "title": "прочитать статью"}
    (d,) = await _parse(env, "на этой неделе прочитать статью")
    assert d.item.start_at is None


async def test_by_the_end_of_the_week_keeps_the_models_deadline(env):
    env.llm.rules["статью"] = {"type": "deadline", "date": "2026-10-18", "title": "прочитать статью"}
    (d,) = await _parse(env, "прочитать статью до конца недели")
    assert d.item.start_at is not None and d.item.start_at.date().isoformat() == "2026-10-18"


@pytest.mark.parametrize("text", ["к вечеру сделать отчёт", "до вечера сделать отчёт", "с утра сделать отчёт",
                                  "к обеду сделать отчёт"])
async def test_a_part_of_day_with_a_preposition_keeps_today(env, text):
    env.llm.rules["отчёт"] = {"type": "task", "date": TODAY, "title": "сделать отчёт"}
    (d,) = await _parse(env, text)
    assert d.item.start_at is not None and d.item.start_at.date().isoformat() == TODAY


@pytest.mark.parametrize("head", ["ПН", "ПОНЕДЕЛЬНИК"])
def test_an_emoji_deed_under_a_day_keeps_the_day(head):
    call, lab = segment_message(f"{head}\n⏰ Созвон\nсдать лабу")
    assert not call.heading and call.day == 0
    assert lab.day == 0


def test_an_emoji_label_with_a_colon_under_a_day_is_a_heading_that_keeps_the_day():
    head, lab = segment_message("ПОНЕДЕЛЬНИК\n🎓 Учёба:\nсдать лабу")
    assert head.heading and lab.day == 0


@pytest.mark.parametrize(("head", "day"), [("пт", 4), ("ПТ", 4), ("Пт:", 4), ("вс", 6), ("пятница", 4)])
def test_a_weekday_alone_on_a_line_is_a_day_header(head, day):
    (lab,) = segment_message(f"{head}\nсдать лабу")
    assert lab.day == day


def test_a_short_weekday_inside_a_line_is_no_header():
    (seg,) = segment_message("пт сдать лабу")
    assert seg.day is None and seg.text == "пт сдать лабу"


# --- today in slang: the model dates «сёдня» right, and the guard against the writing date must know the word as well
# as «сегодня», or the deed loses its day (and its reminders) -------------------------------------------------------

@pytest.mark.parametrize("text", ["сёдня купить батарейки", "седня отправить отчёт декану", "щас позвонить маме",
                                  "отправить отчёт декану до конца дня"])
async def test_today_in_slang_keeps_the_model_s_date(env, text):
    env.llm.rules[text.split()[0]] = {"title": text, "date": TODAY}
    (d,) = await _parse(env, text)
    assert d.item.start_at is not None and d.item.start_at.date().isoformat() == TODAY


@pytest.mark.parametrize(("text", "day"), [("завтро купить батарейки", None), ("в пт купить батарейки", TODAY)])
async def test_the_guard_is_as_it_was_for_a_typo_and_a_weekday(env, text, day):
    """«завтро» is no day word: the writing date the model gave is still dropped; «в пт» on a Friday is today."""
    env.llm.rules["купить"] = {"title": text, "date": TODAY}
    (d,) = await _parse(env, text)
    assert (d.item.start_at.date().isoformat() if d.item.start_at else None) == day


# --- a test is an event on its day, not a deadline ---------------------------------------------

@pytest.mark.parametrize("text, day", [
    ("КР по вычгему 01.12", "2026-12-01"),
    ("экзамен по стате 20.12", "2026-12-20"),
    ("коллоквиум по матану 10.12", "2026-12-10"),
    ("зачёт по физике 22.12", "2026-12-22"),
])
async def test_a_test_is_an_event_not_a_deadline(env, text, day):
    env.llm.rules[text[:6]] = {"type": "deadline", "date": day, "title": text}
    (draft,) = await _parse(env, text)
    assert draft.item.type == ItemType.EVENT


@pytest.mark.parametrize("text, day", [
    ("сдать кр до пт 23.10", "2026-10-23"),
    ("подготовить билеты к экзамену до 15.12", "2026-12-15"),
])
async def test_handing_in_for_a_test_stays_a_deadline(env, text, day):
    env.llm.rules[text[:6]] = {"type": "deadline", "date": day, "title": text}
    (draft,) = await _parse(env, text)
    assert draft.item.type == ItemType.DEADLINE


@pytest.mark.parametrize("text, day", [
    ("Контрольная работа №3, хард 10.12", "2026-12-10"),
    ("Задание: Контрольная 2 (Soft deadline 8 нояб.)", "2026-11-08"),
    ("Принести зачётку в деканат 12.12", "2026-12-12"),
    ("пересдача экзамена 15.12", "2026-12-15"),
])
async def test_a_study_task_or_a_hand_in_about_a_test_stays_a_deadline(env, text, day):
    env.llm.rules[text[:8]] = {"type": "deadline", "date": day, "title": text}
    (draft,) = await _parse(env, text)
    assert draft.item.type == ItemType.DEADLINE
