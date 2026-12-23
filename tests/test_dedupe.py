"""One plan line = one item: copies and re-pins of the plan, twins in the morning plan, the evening check."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from planner.features.proactive import ProactiveFeature
from planner.features.proactive.evening import run_evening
from planner.features.proactive.morning import build_morning
from planner.models import IncomingMessage, Item, ItemStatus, ItemType
from planner.services.dedupe import twins, unique
from planner.text.segment import segment_message
from planner.text.similar import same_title
from tests.fakes import CHAT, make_env, make_msg

MSK = ZoneInfo("Europe/Moscow")
FRI = date(2026, 10, 16)
MON = date(2026, 10, 19)


def at(day: date, hh: int = 0, mm: int = 0) -> datetime:
    return datetime.combine(day, time(hh, mm), tzinfo=MSK)


@pytest.fixture
async def env(db, clock):
    e = await make_env(db, clock, features=[ProactiveFeature()], calendar=False)
    return e


async def owner_item(env, title, day=None, *, hour=None, msg_id=1, type=ItemType.TASK, topic="summary"):
    item = Item(type=type, title=title, status=ItemStatus.ACTIVE, topic=topic,
                start_at=at(day, hour or 0) if day else None, all_day=day is not None and hour is None,
                source_chat_id=CHAT, source_msg_id=msg_id, source_thread_id=10, source_line_hash=f"h{title}{msg_id}")
    return await env.ctx.items.insert(item)


def open_items(items):
    return [i for i in items if i.status in (ItemStatus.ACTIVE, ItemStatus.PROPOSED)]


# --- titles ---------------------------------------------------------------------------------------

@pytest.mark.parametrize(("a", "b", "same"), [
    ("занести справку", "справка - занести", True),
    ("Банк, выписка", "банк выписка", True),
    ("лаба 2", "лаба 3", False),
    ("купить воду", "купить хлеб", False),
    ("купить молоко", "купить молоток", False),  # a shared four-letter start is not the same word
])
def test_same_words_in_any_order_and_form(a, b, same):
    assert same_title(a, b) is same


def test_twins_need_the_same_day_and_never_two_different_times(env):
    a = Item(type=ItemType.EVENT, title="тренировка", start_at=at(MON, 19))
    assert twins(env.ctx, a, a.copy(start_at=at(MON), all_day=True))  # all-day copy of a timed one
    assert not twins(env.ctx, a, a.copy(start_at=at(MON, 10)))
    assert not twins(env.ctx, a, a.copy(start_at=at(MON + timedelta(days=2), 19)))
    eng = Item(type=ItemType.EVENT, title="английский (обяз.)", start_at=at(MON, 10))
    assert twins(env.ctx, eng, eng.copy(title="англ"))  # same time, short form
    assert not twins(env.ctx, eng.copy(start_at=at(MON), all_day=True),
                     eng.copy(title="англ", start_at=at(MON), all_day=True))


def test_a_bare_subject_line_and_its_fuller_line_on_one_day_are_one_deed(env):
    """Both without a time on one day, one title inside the other: one deed when they share the subject, or the
    short line is just its subject's name."""
    day = dict(start_at=at(MON), all_day=True, topic="itmo")
    bare = Item(type=ItemType.TASK, title="матан", subject="матан", **day)
    quiz = Item(type=ItemType.EVENT, title="кр по матану", subject="Математический анализ", **day)
    assert twins(env.ctx, bare, quiz) and twins(env.ctx, quiz, bare)
    talk = Item(type=ItemType.TASK, title="доклад", subject="Химия", **day)
    assert twins(env.ctx, talk, talk.copy(title="доклад по главе 3"))  # the same subject
    assert not twins(env.ctx, talk, quiz.copy(title="доклад по матану"))  # another subject, not a bare line
    assert not twins(env.ctx, bare, quiz.copy(start_at=at(MON + timedelta(days=1))))  # another day
    assert not twins(env.ctx, bare, quiz.copy(start_at=at(MON, 10), all_day=False))  # one has a time
    assert not twins(env.ctx, bare.copy(start_at=None, all_day=False), quiz.copy(start_at=None, all_day=False))
    assert unique(env.ctx, [bare, quiz.copy(source_msg_id=9)]) == [quiz.copy(source_msg_id=9)]


async def test_a_fuller_line_of_a_new_message_takes_the_bare_one_with_its_title(env):
    env.llm.rules["матан"] = {"type": "task", "date": "2026-10-19", "title": "матан", "subject": "матан"}
    await env.ctx.intake.handle_message(make_msg("матан в пн", 1))
    env.llm.rules = {"кр по": {"type": "event", "date": "2026-10-19", "title": "кр по матану",
                               "subject": "Математический анализ"}}
    await env.ctx.intake.handle_message(make_msg("кр по матану в пн", 2))
    (item,) = open_items(await env.ctx.items.query())
    assert (item.title, item.subject, item.type, item.source_msg_id) == (
        "кр по матану", "Математический анализ", ItemType.EVENT, 2)


async def test_a_fuller_line_keeps_a_deadline_and_a_timed_copy_keeps_its_title(env):
    env.llm.rules["матан"] = {"type": "deadline", "date": "2026-10-19", "title": "матан", "subject": "матан"}
    await env.ctx.intake.handle_message(make_msg("матан в пн", 1))
    env.llm.rules = {"кр по": {"type": "task", "date": "2026-10-19", "title": "кр по матану", "subject": "матан"}}
    await env.ctx.intake.handle_message(make_msg("кр по матану в пн", 2))
    (item,) = open_items(await env.ctx.items.query())
    assert (item.title, item.type) == ("кр по матану", ItemType.DEADLINE)  # still a deadline
    env.llm.rules = {"англ": {"type": "event", "date": "2026-10-20", "start_time": "10:00", "title": "англ"}}
    await env.ctx.intake.handle_message(make_msg("англ вт 10:00", 3))
    env.llm.rules = {"англ": {"type": "event", "date": "2026-10-20", "start_time": "10:00",
                              "title": "английский (обяз.)"}}
    await env.ctx.intake.handle_message(make_msg("английский (обяз.) вт 10:00", 4))
    assert "англ" in {i.title for i in open_items(await env.ctx.items.query())}  # a timed copy: titles as before


# --- intake: a copy of the plan adopts the existing items ----------------------------------------

async def test_reposted_plan_does_not_duplicate_items(env):
    plan = "ВТОРНИК (тренировка)\nсправка - занести\n\nБанк, выписка"
    first = await env.ctx.intake.handle_message(make_msg(plan, 1))
    assert len(first) == 3
    again = await env.ctx.intake.handle_message(make_msg(plan.replace("справка - занести", "занести справку"), 2))
    assert again == []  # nothing new
    items = open_items(await env.ctx.items.query())
    assert len(items) == 3
    assert {i.source_msg_id for i in items} == {2}  # moved to the newest copy (the re-pinned plan)
    assert env.tg.reactions == [(1, "👌"), (2, "👌")]


async def test_edit_of_the_new_copy_closes_the_adopted_item(env):
    plan = "Банк, выписка\nкупить воду"
    await env.ctx.intake.handle_message(make_msg(plan, 1))
    await env.ctx.intake.handle_message(make_msg(plan, 2))
    await env.ctx.intake.handle_edit(make_msg("купить воду", 2, edited=at(FRI, 13)))
    titles = {i.title: i.status for i in await env.ctx.items.query()}
    assert titles == {"Банк, выписка": ItemStatus.DONE, "купить воду": ItemStatus.ACTIVE}


async def test_copy_with_a_time_gives_the_all_day_item_its_time(env):
    env.llm.rules["созвон"] = {"type": "event", "date": "2026-10-19", "title": "созвон"}
    await env.ctx.intake.handle_message(make_msg("созвон в пн", 1))
    env.llm.rules["созвон"] = {"type": "event", "date": "2026-10-19", "start_time": "15:00", "title": "созвон"}
    await env.ctx.intake.handle_message(make_msg("созвон в пн 15:00", 2))
    (item,) = open_items(await env.ctx.items.query())
    assert not item.all_day and item.start_at == at(MON, 15)


async def test_same_line_twice_in_one_message_stays_two_items(env):
    items = await env.ctx.intake.handle_message(make_msg("купить воду\nкупить воду", 1))
    assert len(items) == 2


# --- headings and stale dates ---------------------------------------------------------------------

STUDY_TEMPLATE = """потом
    сделать:
    сдать/залить

эта неделя
    сделать:
    тв - дз4

сдать/залить:
    стата - лаба 2

ещё:"""


def test_study_template_labels_are_headings():
    segs = segment_message(STUDY_TEMPLATE)
    assert [s.text for s in segs if not s.heading] == ["тв - дз4", "стата - лаба 2"]


async def test_headings_never_become_items_even_if_the_model_returns_them(env):
    env.llm.rules["ССЫЛКИ НЕДЕЛИ"] = {"type": "note"}
    items = await env.ctx.intake.handle_message(make_msg("ССЫЛКИ НЕДЕЛИ\nстату деф", 1))
    assert [i.title for i in items] == ["стату деф"]


async def test_edit_of_an_old_message_does_not_date_undated_lines_next_year(env):
    written = datetime(2026, 9, 12, 14, 0, tzinfo=MSK)
    env.llm.rules["лаба"] = {"date": "2026-09-12"}  # the model took the writing date
    msg = IncomingMessage(chat_id=CHAT, msg_id=5, thread_id=20, date=written, text="стата - лаба 2", kind="text",
                          edited_date=at(FRI, 12), topic="itmo")
    (item,) = await env.ctx.intake.handle_message(msg)
    assert item.start_at is None


# --- morning: twins shown once ----------------------------------------------------------------------

async def test_morning_shows_each_twin_once(env):
    env.clock.set(at(MON, 10))
    await owner_item(env, "тренировка", MON, msg_id=1, type=ItemType.EVENT, topic="gym")
    await owner_item(env, "тренировка", MON, hour=19, msg_id=2, type=ItemType.EVENT, topic="gym")
    await owner_item(env, "занести справку", MON, msg_id=1)
    await owner_item(env, "справка - занести", MON, msg_id=2)
    text = await build_morning(env.ctx, MON)
    assert text.count("тренировка") == 1 and "19:00 тренировка" in text
    assert text.count("справк") == 1


def test_unique_keeps_two_trainings_at_different_times(env):
    a = Item(type=ItemType.EVENT, title="тренировка", start_at=at(MON, 10), id=1)
    b = a.copy(start_at=at(MON, 19), id=2)
    assert unique(env.ctx, [a, b]) == [a, b]


# --- evening check: the owner's plan is the truth -----------------------------------------------------

async def test_evening_check_lists_events_as_done_and_tasks_with_one_button(env):
    env.clock.set(at(MON, 22))
    await env.ctx.kv.set("evening_check", True)
    await owner_item(env, "тренировка", MON, hour=19, msg_id=1, type=ItemType.EVENT, topic="gym")
    task = await owner_item(env, "справка - занести", MON, msg_id=1)
    msg = env.tg.messages[await run_evening(env.ctx)]
    lines = msg.text.splitlines()
    assert lines[0] == "🌙 <b>Вечер, пн, 19 окт</b>"
    assert lines[1] == "Было: тренировка 19:00"
    assert "• справка - занести" in lines
    assert msg.buttons() == [f"p:done:{task.id}"]  # no На завтра / Снять, nothing for the training


async def test_evening_check_was_lists_only_started_events_and_counts_other_matches(env):
    env.clock.set(at(MON, 21))
    await env.ctx.kv.set("evening_check", True)
    await env.ctx.kv.set("sport_teams", [{"id": 301, "name": "Севилья"}])
    await owner_item(env, "тренировка", MON, hour=19, msg_id=1, type=ItemType.EVENT, topic="gym")
    await owner_item(env, "кино", MON, hour=23, msg_id=2, type=ItemType.EVENT)  # not started yet
    for n, (title, teams) in enumerate((("⚽ Севилья — Интер (ЛЧ)", [301, 302]),
                                        ("⚽ Бавария — ПСЖ (ЛЧ)", [303, 304]),
                                        ("⚽ Аякс — Порту (ЛЧ)", [305, 306]))):
        await env.ctx.items.insert(Item(type=ItemType.EVENT, title=title, status=ItemStatus.ACTIVE, topic="sport",
                                        start_at=at(MON, 20, n), meta={"teams": teams}))
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="⚽ Челси — Арсенал (ЛЧ)", status=ItemStatus.ACTIVE,
                                    topic="sport", start_at=at(MON, 22), meta={"teams": [307, 308]}))
    lines = env.tg.messages[await run_evening(env.ctx)].text.splitlines()
    assert lines[1] == "Было: тренировка 19:00 · ⚽ Севилья — Интер (ЛЧ) 20:00 · ЛЧ: 2 матча"


async def test_evening_check_never_moves_unanswered_tasks(env):
    env.clock.set(at(MON, 22))
    await env.ctx.kv.set("evening_check", True)
    task = await owner_item(env, "справка - занести", MON, msg_id=1)
    await run_evening(env.ctx)
    env.clock.set(at(MON + timedelta(days=1), 22))
    await run_evening(env.ctx)
    assert (await env.ctx.items.get(task.id)).start_at == at(MON)


async def test_evening_check_asks_about_bot_known_events_missing_from_the_plan(env):
    env.clock.set(at(MON, 22))
    await env.ctx.kv.set("evening_check", True)
    tue = MON + timedelta(days=1)
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="вычгем (очно)", status=ItemStatus.ACTIVE,
                                    start_at=at(tue, 10)))
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="ЛЧ: Севилья — Интер", status=ItemStatus.ACTIVE,
                                    start_at=at(tue, 22)))
    await owner_item(env, "вычгем", tue, msg_id=1, type=ItemType.EVENT)  # already in the plan
    text = env.tg.messages[await run_evening(env.ctx)].text
    assert "Не забыли?" in text and "ЛЧ: Севилья — Интер 22:00" in text
    assert "вычгем (очно)" not in text


async def test_evening_check_ignores_weekly_classes(env):
    env.clock.set(at(MON + timedelta(days=1), 22))  # Tuesday: the class is tomorrow
    await env.ctx.kv.set("evening_check", True)
    await env.ctx.kv.set("ask_mood", False)
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="немецкий", status=ItemStatus.ACTIVE,
                                    start_at=at(MON + timedelta(days=2), 10),
                                    meta={"schedule_key": "lang", "rrule": "FREQ=WEEKLY;BYDAY=WE"}))
    assert await run_evening(env.ctx) is None


# --- weekly summary in check mode ---------------------------------------------------------------------

@pytest.mark.nonprod(plan_source="pin")
async def test_weekly_counts_passed_trainings_and_shows_each_once(env):
    from planner.features.proactive.weekly import run_weekly

    sun = MON + timedelta(days=6)
    env.clock.set(at(sun, 18))
    await env.ctx.kv.set("evening_check", True)
    for msg_id in (1, 2):  # the same plan twice
        await owner_item(env, "тренировка", MON, hour=19, msg_id=msg_id, type=ItemType.EVENT, topic="gym")
    await owner_item(env, "тренировка", MON + timedelta(days=2), hour=19, type=ItemType.EVENT, topic="gym")
    nxt = MON + timedelta(days=7)
    await owner_item(env, "тренировка", nxt, hour=19, msg_id=1, type=ItemType.EVENT, topic="gym")
    await owner_item(env, "тренировка", nxt, msg_id=2, type=ItemType.EVENT, topic="gym")
    first, second = await run_weekly(env.ctx)
    summary = env.tg.messages[first].text
    assert "Тренировок: 2" in summary and "Не закрыто из плана недели: 0" in summary
    assert "поправь свой закреп" in summary
    assert env.tg.messages[second].text.splitlines()[0] == "ПОНЕДЕЛЬНИК (тренировка 19:00)"


# --- spaced times «- 11 00» ---------------------------------------------------------------------------

async def test_spaced_time_reaches_the_model_as_a_time_and_leaves_the_title(env):
    env.llm.rules["паспорт"] = {"type": "event", "date": "2026-10-20", "start_time": "11:00",
                                "title": "фото на паспорт - 11:00"}
    (item,) = await env.ctx.intake.handle_message(make_msg("фото на паспорт - 11 00", 401))
    assert "фото на паспорт - 11:00" in env.llm.calls[-1][2]  # the model saw a real time
    assert item.title == "фото на паспорт" and not item.all_day and item.start_at.hour == 11


async def test_a_line_moved_out_of_a_day_header_loses_the_header_date(env):
    (item, _) = await env.ctx.intake.handle_message(make_msg("ПОНЕДЕЛЬНИК\nлаба\n\nзанести справку", 7))
    assert item.start_at is not None
    await env.ctx.intake.handle_edit(make_msg("ПОНЕДЕЛЬНИК\n\nзанести справку\nлаба", 7, edited=at(FRI, 13)))
    moved = [i for i in await env.ctx.items.query() if i.title == "лаба" and i.status == ItemStatus.ACTIVE]
    assert moved and moved[0].start_at is None
