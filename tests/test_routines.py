"""Routines: «каждую сб купить воду» is one series; «Сделано» marks one day; the weekly summary counts them."""

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from planner.features.proactive import ProactiveFeature
from planner.features.proactive.buttons import press
from planner.features.proactive.evening import run_evening
from planner.features.proactive.handlers import build_router  # noqa: F401
from planner.features.proactive.weekly import run_weekly, week_stats
from planner.models import ItemStatus, ItemType
from planner.text.repeat import describe, parse_repeat, strip_repeat
from tests.fakes import CHAT, make_env, make_msg

MSK = ZoneInfo("Europe/Moscow")
MON = date(2026, 10, 26)
SAT = date(2026, 10, 31)


def at(day: date, hh: int = 0, mm: int = 0) -> datetime:
    return datetime.combine(day, time(hh, mm), tzinfo=MSK)


@pytest.fixture
async def env(db, clock):
    e = await make_env(db, clock, features=[ProactiveFeature()], calendar=False)
    await e.ctx.kv.set("evening_check", True)
    e.clock.set(at(MON, 12))
    return e


@pytest.mark.parametrize(("text", "rrule"), [
    ("каждую сб купить воду", "FREQ=WEEKLY;BYDAY=SA"),
    ("по пн и чт 21:00 разобрать почту", "FREQ=WEEKLY;BYDAY=MO,TH"),
    ("раз в 2 недели сменить фильтр", "FREQ=WEEKLY;BYDAY=MO;INTERVAL=2"),
    ("каждый день зарядка", "FREQ=DAILY"),
    ("по будням созвон", "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"),
    ("по вторникам и пятницам стата", "FREQ=WEEKLY;BYDAY=TU,FR"),
])
def test_repeat_phrases_become_rules(text, rrule):
    rep = parse_repeat(text)
    assert rep is not None
    assert rep.rrule(rep.first_on_or_after(MON)) == rrule


@pytest.mark.parametrize(("text", "rrule"), [
    ("стрижка раз в 14 дней", "FREQ=DAILY;INTERVAL=14"),
    ("каждые 3 дня полить цветы", "FREQ=DAILY;INTERVAL=3"),
    ("раз в десять дней полить кактус", "FREQ=DAILY;INTERVAL=10"),
    ("раз в 5 недель стрижка", "FREQ=WEEKLY;BYDAY=MO;INTERVAL=5"),
    ("каждые 12 недель к зубному", "FREQ=WEEKLY;BYDAY=MO;INTERVAL=12"),
    ("раз в шесть недель стрижка", "FREQ=WEEKLY;BYDAY=MO;INTERVAL=6"),
    ("каждые одиннадцать недель фильтр", "FREQ=WEEKLY;BYDAY=MO;INTERVAL=11"),
])
def test_intervals_in_days_and_up_to_twelve_in_words(text, rrule):
    rep = parse_repeat(text)
    assert rep is not None and rep.rrule(rep.first_on_or_after(MON)) == rrule


@pytest.mark.parametrize(("text", "title"), [
    ("стрижка каждые 2 недели в сб", "стрижка"),
    ("раз в две недели во вторник стрижка", "стрижка"),
    ("раз в 14 дней стрижка", "стрижка"),
    ("каждую пт купить билет на концерт в сб", "купить билет на концерт в сб"),
    ("раз в 2 недели в ср сверить расход в среднем", "сверить расход в среднем"),
])
def test_the_day_of_the_rule_leaves_the_title(text, title):
    assert strip_repeat(text, parse_repeat(text)) == title


@pytest.mark.parametrize("text", ["купить воду в сб", "дз до пт", "дз по матану", "сделать к сб"])
def test_one_off_lines_are_not_routines(text):
    assert parse_repeat(text) is None


def test_rules_are_described_in_words():
    assert describe("FREQ=WEEKLY;BYDAY=MO,TH") == "пн, чт"
    assert describe("FREQ=WEEKLY;BYDAY=SA;INTERVAL=2") == "раз в 2 нед.: сб"
    assert describe("FREQ=DAILY") == "каждый день"


async def test_a_routine_line_becomes_one_series_starting_at_the_next_matching_day(env):
    (item,) = await env.ctx.intake.handle_message(make_msg("каждую сб купить воду", 1, date=at(MON, 11)))
    assert item.meta["rrule"] == "FREQ=WEEKLY;BYDAY=SA" and item.meta["routine"] is True
    assert item.start_at == at(SAT) and item.all_day and item.status == ItemStatus.ACTIVE


async def test_the_model_cannot_lose_the_rule_and_a_timed_routine_keeps_its_time(env):
    env.llm.rules["почту"] = {"type": "task", "start_time": "21:00", "date": "2026-10-26"}
    (item,) = await env.ctx.intake.handle_message(make_msg("по пн и чт 21:00 разобрать почту", 2, date=at(MON, 11)))
    assert item.start_at == at(MON, 21) and not item.all_day
    assert item.meta["rrule"] == "FREQ=WEEKLY;BYDAY=MO,TH"


async def test_the_same_routine_in_a_copy_of_the_plan_is_not_duplicated(env):
    await env.ctx.intake.handle_message(make_msg("каждую сб купить воду", 1, date=at(MON, 11)))
    env.clock.set(at(MON + timedelta(days=3), 12))
    again = await env.ctx.intake.handle_message(
        make_msg("каждую субботу купить воду", 2, date=at(MON + timedelta(days=3), 11)))
    assert again == []
    routines = [i for i in await env.ctx.items.query(statuses=[ItemStatus.ACTIVE]) if i.meta.get("rrule")]
    assert len(routines) == 1 and routines[0].source_msg_id == 2


async def test_editing_the_repeat_out_of_the_line_makes_it_a_one_off(env):
    await env.ctx.intake.handle_message(make_msg("каждую сб купить воду", 1, date=at(MON, 11)))
    await env.ctx.intake.handle_edit(make_msg("купить воду в сб", 1, date=at(MON, 11), edited=at(MON, 13)))
    (item,) = await env.ctx.items.by_source(CHAT, 1)
    assert "rrule" not in item.meta


async def test_evening_asks_about_the_routine_and_done_marks_one_day_only(env):
    (item,) = await env.ctx.intake.handle_message(make_msg("каждую сб купить воду", 1, date=at(MON, 11)))
    env.clock.set(at(SAT, 22))
    msg_id = await run_evening(env.ctx)
    sent = env.tg.messages[msg_id]
    assert "🔁 купить воду" in sent.text
    assert sent.buttons() == [f"p:rdone:{item.id}:{SAT:%Y%m%d}", f"p:rskip:{item.id}:{SAT:%Y%m%d}"]
    assert await press(env.ctx, f"p:rdone:{item.id}", chat_id=CHAT, msg_id=msg_id) == "Отмечено"
    assert "✔️ сделано" in env.tg.messages[msg_id].text
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.ACTIVE  # the series lives on
    env.clock.set(at(SAT + timedelta(days=7), 22))
    nxt = await run_evening(env.ctx)
    assert nxt is not None and "купить воду" in env.tg.messages[nxt].text  # next Saturday is asked again


async def test_a_marked_day_is_not_asked_twice_and_skip_is_recorded(env):
    from planner.features.proactive import routines

    (item,) = await env.ctx.intake.handle_message(make_msg("каждый день зарядка", 1, date=at(MON, 11)))
    env.clock.set(at(MON, 22))
    msg_id = await run_evening(env.ctx)
    assert await press(env.ctx, f"p:rskip:{item.id}", chat_id=CHAT, msg_id=msg_id) == "Пропустил"
    assert await routines.status_on(env.ctx.db, item.id, MON) == "skipped"
    assert await routines.due_unmarked(env.ctx, MON) == []


@pytest.mark.nonprod(plan_source="pin")
async def test_weekly_counts_marked_routine_days(env):
    from planner.features.proactive import routines

    (item,) = await env.ctx.intake.handle_message(make_msg("каждый день зарядка", 1, date=at(MON, 11)))
    for day, status in ((MON, "done"), (MON + timedelta(days=1), "done"), (MON + timedelta(days=2), "skipped")):
        await routines.mark(env.ctx.db, item.id, day, status, env.clock.now())
    wed = MON + timedelta(days=2)
    env.clock.set(at(wed, 18))
    stats = await week_stats(env.ctx, wed)
    assert (stats.routines_done, stats.routines_planned) == (2, 3)
    sun = MON + timedelta(days=6)
    env.clock.set(at(sun, 18))
    first, _ = await run_weekly(env.ctx)
    assert "Рутины: 2 из 6" in env.tg.messages[first].text  # Sunday, unmarked before its evening card, is no miss


async def test_trainings_and_classes_are_never_asked_about(env):
    from planner.features.proactive import routines
    from planner.models import Item

    await env.ctx.items.insert(Item(type=ItemType.TASK, title="зал", status=ItemStatus.ACTIVE, topic="gym",
                                    start_at=at(MON, 19), meta={"rrule": "FREQ=DAILY"}))
    assert await routines.due_unmarked(env.ctx, MON) == []


async def in_me(env, text, msg_id=1):
    env.llm.rules = {"": {"type": "task", "title": text}}
    return (await env.ctx.intake.capture(replace(make_msg(text, msg_id, date=at(MON, 11)), topic="me"))).created


@pytest.mark.parametrize("text", [
    "по выходным думаю о переезде",
    "каждый день листаю ленту — надо меньше",
    "каждые выходные одно и то же",
    "прочитал про режим сна\nпишут, что раз в 2 недели стоит его пересматривать\nинтересно, попробовать",
    "раз в 2 недели хожу. надо чаще",
    "раз в 2 недели хожу — надо чаще",
    "я бы раз в 2 недели выбирался куда-нибудь за город",
    "раз в неделю думаю о переезде",
])
async def test_a_dateless_musing_in_a_note_topic_stays_one_note(env, text):
    (item,) = await in_me(env, text)
    assert (item.type, item.title) == (ItemType.NOTE, text) and "rrule" not in item.meta
    assert env.llm.calls == []


@pytest.mark.parametrize("text", [
    "стрижка раз в 2 недели",
    "раз в 14 дней полить цветы",
    "поменять фильтр в кувшине раз в 3 недели.",
])
async def test_a_short_interval_deed_in_a_note_topic_is_a_routine(env, text):
    (item,) = await in_me(env, text)
    assert item.type == ItemType.TASK and item.meta["routine"] is True


@pytest.mark.parametrize(("text", "first"), [
    ("раз в 2 недели стрижка", MON + timedelta(days=14)),
    ("раз в 14 дней полить цветы", MON + timedelta(days=14)),
    ("каждую неделю полить кактус", MON + timedelta(days=7)),
    ("раз в месяц передать показания", date(2026, 11, 26)),
])
async def test_a_rule_without_a_day_is_not_asked_about_on_the_day_it_is_made(env, text, first):
    from planner.features.proactive import routines

    (item,) = await env.ctx.intake.handle_message(make_msg(text, 1, date=at(MON, 11)))
    assert item.start_at == at(first)
    assert await routines.due_unmarked(env.ctx, MON) == []
    assert [i.id for i in await routines.due_unmarked(env.ctx, first)] == [item.id]


@pytest.mark.parametrize("text", [
    "каждый день зарядка", "раз в 2 недели в пн стрижка", "сегодня стрижка, дальше раз в 2 недели"])
async def test_a_rule_that_names_today_starts_today(env, text):
    (item,) = await env.ctx.intake.handle_message(make_msg(text, 1, date=at(MON, 11)))
    assert item.start_at == at(MON)


@pytest.mark.parametrize(("text", "interval"), [("раз в 52 недели к врачу", 52), ("раз в 365 дней к врачу", 365)])
def test_the_longest_interval_is_a_year(text, interval):
    rep = parse_repeat(text)
    assert rep is not None and rep.interval == interval


@pytest.mark.parametrize("text", [
    "раз в 53 недели к врачу", "раз в 366 дней к врачу", "раз в 0 дней", "раз в 0 недель",
    "каждые 60 недель по пн отчёт",
])
def test_an_interval_out_of_range_is_not_read_as_weekly(text):
    assert parse_repeat(text) is None


async def test_the_list_says_when_it_was_last_done(env):
    from planner.features.proactive import routines

    empty = await routines.listing(env.ctx)
    assert "«раз в 2 недели стрижка»" in empty
    assert any("раз в 2 недели стрижка" in line for line in ProactiveFeature().help())
    (item,) = await env.ctx.intake.handle_message(make_msg("раз в 2 недели стрижка", 1, date=at(MON, 11)))
    env.clock.set(at(MON + timedelta(days=14), 12))
    assert (await routines.listing(env.ctx)).splitlines()[1].endswith("пн · ещё не было")  # due today: no «0/1»
    env.clock.set(at(MON, 12))
    await routines.mark(env.ctx.db, item.id, MON, "done", env.clock.now())
    await routines.mark(env.ctx.db, item.id, MON + timedelta(days=5), "skipped", env.clock.now())
    assert await routines.last_done(env.ctx.db, item.id) == MON
    assert "· последний раз сегодня" in await routines.listing(env.ctx)
    env.clock.set(at(MON + timedelta(days=9), 12))
    assert "· последний раз 9 дн. назад" in await routines.listing(env.ctx)


async def test_routines_command_lists_and_removes(env):
    from planner.features.proactive import routines

    await env.ctx.intake.handle_message(make_msg("каждую сб купить воду", 1, date=at(MON, 11)))
    text = await routines.listing(env.ctx)
    assert "1. купить воду — сб" in text
    assert "Убрал" in await routines.remove(env.ctx, 1)
    assert "Рутин пока нет" in await routines.listing(env.ctx)


async def test_the_screen_hook_is_registered_by_the_feature(env):
    """Mini App «Рутины»: the webapp reaches the feature only through ctx."""
    from planner.features.proactive import routines

    api = env.ctx.routines_api
    assert api is not None
    assert (api.overview, api.add, api.drop) == (routines.overview, routines.add, routines.drop)


async def test_add_writes_a_routine_without_the_model_and_undo_takes_it_back(env):
    from planner.features.proactive import routines

    got = await routines.add(env.ctx, "  каждую сб   купить воду ")
    assert got == {"id": got["id"], "title": "купить воду", "rule_text": "сб"}
    assert env.llm.calls == []  # the same rules as a phrase, no model
    (row,) = await routines.overview(env.ctx)
    assert row == {"id": got["id"], "title": "купить воду", "rule": "FREQ=WEEKLY;BYDAY=SA", "rule_text": "сб",
                   "done": 0, "planned": 0, "last_done": None}
    item = await env.ctx.items.get(got["id"])
    assert item.status == ItemStatus.ACTIVE and item.topic == "summary" and item.source_msg_id is None
    assert item.start_at.date() == SAT
    restored, _, _, _ = await env.ctx.actions.undo_last()
    assert [i.id for i in restored] == [got["id"]]
    assert await routines.overview(env.ctx) == []


async def test_add_without_a_repeat_writes_nothing(env):
    from planner.features.proactive import routines

    for text in ("купить воду", "", "   ", "завтра купить воду"):
        got = await routines.add(env.ctx, text)
        assert set(got) == {"error"} and "повтор" in got["error"]
    assert await routines.routines(env.ctx) == []


async def test_add_the_same_routine_twice_keeps_one(env):
    from planner.features.proactive import routines

    first = await routines.add(env.ctx, "каждую сб купить воду")
    assert "existing" not in first
    assert await routines.add(env.ctx, "каждую сб купить воду") == {**first, "existing": True}
    assert len(await routines.routines(env.ctx)) == 1


async def test_overview_counts_four_weeks_and_the_last_done_day(env):
    from planner.features.proactive import routines

    got = await routines.add(env.ctx, "каждый день зарядка")
    start = (await env.ctx.items.get(got["id"])).start_at.date()
    assert start == MON  # no day said: today, as a phrase in the chat
    await routines.mark(env.ctx.db, got["id"], start, "done", env.clock.now())
    env.clock.set(at(start + timedelta(days=2), 12))
    (row,) = await routines.overview(env.ctx)
    assert (row["done"], row["planned"], row["last_done"]) == (1, 2, start.isoformat())  # today, unmarked: not yet


async def test_drop_by_id_and_title_and_a_stale_one_is_refused(env):
    from planner.features.proactive import routines

    got = await routines.add(env.ctx, "каждую сб купить воду")
    assert await routines.drop(env.ctx, got["id"], "не то название") is None
    assert await routines.drop(env.ctx, got["id"] + 100, "купить воду") is None
    assert await routines.drop(env.ctx, got["id"], "купить воду") == {"removed": "купить воду"}
    assert (await env.ctx.items.get(got["id"])).status == ItemStatus.DROPPED
    assert await routines.drop(env.ctx, got["id"], "купить воду") is None  # gone already
    await env.ctx.actions.undo_last()
    assert [r["id"] for r in await routines.overview(env.ctx)] == [got["id"]]


# --- today is not a miss until it is marked (a new «по ср и сб» must not read «0/1» on a Wednesday) ----------------

async def test_a_routine_due_today_and_unmarked_is_no_miss_yet(env):
    from planner.features.proactive import routines

    got = await routines.add(env.ctx, "каждый день зарядка")  # starts today, MON 12:00; the evening card has not come
    item = await env.ctx.items.get(got["id"])
    line = (await routines.listing(env.ctx)).splitlines()[1]
    assert line.endswith("· ещё не было") and "0/1" not in line
    assert await routines.streak_text(env.ctx, item, MON) == ""
    (row,) = await routines.overview(env.ctx)
    assert (row["done"], row["planned"]) == (0, 0)
    assert await routines.week_counts(env.ctx, MON, MON) == (0, 0)


async def test_a_day_marked_today_counts_and_yesterdays_miss_still_does(env):
    from planner.features.proactive import routines

    got = await routines.add(env.ctx, "каждый день зарядка")
    item = await env.ctx.items.get(got["id"])
    await routines.mark(env.ctx.db, got["id"], MON, "done", env.clock.now())
    assert await routines.streak_text(env.ctx, item, MON) == "1/1 за 4 нед."
    assert await routines.week_counts(env.ctx, MON, MON) == (1, 1)
    await routines.mark(env.ctx.db, got["id"], MON, "skipped", env.clock.now())  # skipped: planned, not done
    assert await routines.week_counts(env.ctx, MON, MON) == (0, 1)
    tue = MON + timedelta(days=1)
    env.clock.set(at(tue, 12))  # MON unmarked would be a miss; TUE is today and unmarked
    await routines.mark(env.ctx.db, got["id"], MON, "done", env.clock.now())
    assert await routines.streak_text(env.ctx, item, tue) == "1/1 за 4 нед."
    env.clock.set(at(tue + timedelta(days=1), 12))  # TUE passed unmarked: now it is a miss
    assert await routines.streak_text(env.ctx, item, tue + timedelta(days=1)) == "1/2 за 4 нед."
    assert await routines.week_counts(env.ctx, MON, tue + timedelta(days=1)) == (1, 2)


@pytest.mark.parametrize("n", range(7))
async def test_a_new_routine_reads_the_same_on_every_weekday(env, n):
    """The Mini App's e2e adds «по ср и сб» on whatever day the suite runs; on a Wed or a Sat it must not read «0/1»."""
    from planner.features.proactive import routines

    env.clock.set(at(MON + timedelta(days=n), 12))
    await routines.add(env.ctx, "полить цветы по ср и сб")
    (row,) = await routines.overview(env.ctx)
    assert (row["done"], row["planned"], row["last_done"]) == (0, 0, None)
    assert (await routines.listing(env.ctx)).splitlines()[1].endswith("ср, сб · ещё не было")
