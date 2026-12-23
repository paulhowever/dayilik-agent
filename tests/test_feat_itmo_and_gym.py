"""links feature: itmo stages and ITMO-day, gym countdown/stats/plan. The days, the goal and the classes are made up
and set here: no test reads the owner's."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from planner.features.links import LinksFeature, gym
from planner.features.schedule import itmo
from planner.models import Item, ItemStatus, ItemType
from tests.fakes import CHAT, make_env

MSK = ZoneInfo("Europe/Moscow")


async def his_days(ctx):
    for key, value in {"itmo_day": "thu", "lab_day": "thu", "gym_days": ["tue", "fri"],
                       "gym_goal_date": "2026-12-04"}.items():
        await ctx.kv.set(key, value)


@pytest.fixture
async def env(db, clock):
    feature = LinksFeature()
    e = await make_env(db, clock, features=[feature])
    e.feature = feature
    await his_days(e.ctx)
    return e


async def add(env, title, *, type="event", topic="summary", start=None, all_day=False, accept=True,
              msg_id=None, thread_id=None, subject=None, stage=None, meta=None):
    draft = Item(type=ItemType(type), title=title, topic=topic, start_at=start, all_day=all_day,
                 subject=subject, stage=stage, meta=meta or {},
                 source_chat_id=CHAT if msg_id else None, source_msg_id=msg_id, source_thread_id=thread_id)
    (item,) = await env.ctx.actions.propose([draft])
    if accept:
        item = await env.ctx.actions.accept(item.id)
    return item


def at(y, m, d, hh=0, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=MSK)


# --- itmo -----------------------------------------------------------------------------


async def test_itmo_groups_by_subject_with_stages(env):
    lab = await add(env, "лаба 3", type="deadline", topic="itmo", subject="вычгем", stage="do",
                    start=at(2026, 10, 22), all_day=True, msg_id=3, thread_id=20)
    await add(env, "дз 5", type="task", topic="itmo", subject="стата", stage="defend")
    await add(env, "справку залить", type="task", topic="itmo", accept=False)
    await add(env, "чужое", type="task", topic="work")
    await env.ctx.actions.done(lab.id)  # сделать -> задефать

    text = await itmo.overview(env.ctx)
    assert text.split("\n") == [
        "🎓 <b>ИТМО: открытое</b>",
        "<b>вычгем</b>",
        '• <a href="https://t.me/c/1234567890/20/3">лаба 3</a> · задефать · до чт, 22 окт',
        "<b>стата</b>",
        "• дз 5 · задефать",
        "<b>без предмета</b>",
        "• ❔ справку залить",
        "❔ — карточка ещё не принята",
    ]


async def test_itmo_groups_by_his_subject_with_its_next_class_soonest_first(env):
    """«стата» and the my.itmo name are one subject, said as he writes it, with its
    next class; the group with the nearest deadline goes first."""
    msa, yaz = "Математическая статистика", "Общее языкознание"
    await add(env, f"{msa} (практика)", topic="itmo", start=at(2026, 10, 22, 16), meta={"source": "myitmo:1:x"})
    await add(env, f"{yaz} (лекция)", topic="itmo", start=at(2026, 10, 20, 12, 10), meta={"source": "myitmo:2:x"})
    await add(env, "дз 2", type="deadline", topic="itmo", subject=yaz, start=at(2026, 11, 8), all_day=True)
    await add(env, "стату деф", type="deadline", topic="itmo", subject="стата", start=at(2026, 10, 28), all_day=True)
    await add(env, "лаба 2", type="deadline", topic="itmo", subject=msa, start=at(2026, 10, 24), all_day=True)

    assert (await itmo.overview(env.ctx)).split("\n") == [
        "🎓 <b>ИТМО: открытое</b>",
        "<b>стата</b> · пара чт, 22 окт 16:00",
        "• лаба 2 · до сб, 24 окт",
        "• стату деф · до ср, 28 окт",
        "<b>яз</b> · пара вт, 20 окт 12:10",
        "• дз 2 · до вс, 8 нояб",
    ]


async def test_subj_is_one_subject_its_next_class_and_its_open_work(env):
    """/subj яз; an unknown one names his subjects."""
    yaz = "Общее языкознание"
    await add(env, f"{yaz} (лекция)", topic="itmo", start=at(2026, 10, 20, 12, 10), meta={"source": "myitmo:2:x"})
    await add(env, "дз 2", type="deadline", topic="itmo", subject=yaz, start=at(2026, 11, 8), all_day=True)
    await add(env, "лаба 1", type="deadline", topic="itmo", subject="стата", start=at(2026, 10, 24), all_day=True)
    assert (await itmo.subject_view(env.ctx, "яз")).split("\n") == [
        "<b>яз</b> — Общее языкознание",
        "Пара: вт, 20 окт 12:10",
        "• дз 2 · до вс, 8 нояб",
    ]
    assert await itmo.subject_view(env.ctx, "матан") == "Нет такого предмета. Есть: яз"
    assert (await itmo.subject_view(env.ctx, "")).startswith("🎓 <b>ИТМО: открытое</b>")


async def test_itmo_day_morning_section(env):
    await add(env, "лаба 1", type="task", topic="itmo", subject="матан", stage="do", start=at(2026, 12, 1))
    tue, thu = date(2026, 10, 20), date(2026, 10, 22)
    assert itmo.morning_section in env.ctx.morning_sections
    text = await itmo.morning_section(env.ctx, thu)
    assert text == "🎓 <b>Лабы:</b> лаба 1"
    assert await itmo.morning_section(env.ctx, tue) is None
    await env.ctx.kv.set("lab_day", "tue")  # Rhythm moved the lab day (set_lab_day)
    assert await itmo.morning_section(env.ctx, tue) is not None
    assert await itmo.morning_section(env.ctx, thu) is None
    await env.ctx.kv.set("lab_day", None)  # no lab day: the ITMO day
    await env.ctx.kv.set("itmo_day", "fri")
    assert await itmo.morning_section(env.ctx, date(2026, 10, 23)) is not None


async def test_itmo_overview_and_lab_line_fit_one_message(env):
    for n in range(80):
        await add(env, f"лаба {n} " + "очень длинное название работы " * 3, type="task", topic="itmo",
                  subject=f"предмет {n % 7}", stage="do", start=at(2026, 12, 1))
    text = await itmo.overview(env.ctx)
    assert len(text) <= 4096 and text.split("\n")[-1].startswith("…и ещё ")
    line = await itmo.morning_section(env.ctx, date(2026, 10, 22))
    assert len(line) < 4096 and line.endswith(f"ещё {80 - itmo.LAB_LINE_MAX}")


async def test_itmo_reminder_rule_uses_last_itmo_day_before_the_deadline(env):
    rule = itmo.reminder_rule
    assert rule in env.ctx.reminder_rules
    between = await add(env, "дз", type="deadline", topic="itmo", start=at(2026, 10, 26), all_day=True)  # Mon
    on_day = await add(env, "лаба", type="deadline", topic="itmo", start=at(2026, 10, 29), all_day=True)  # Thu
    other = await add(env, "отчёт", type="deadline", topic="work", start=at(2026, 10, 26), all_day=True)

    mon, thu = date(2026, 10, 26), date(2026, 10, 29)
    assert await rule(env.ctx, between, mon, date(2026, 10, 22)) is True  # last Thursday before Monday 26
    assert await rule(env.ctx, between, mon, date(2026, 10, 23)) is None
    assert await rule(env.ctx, between, mon, mon) is None  # default offsets handle the day itself
    assert await rule(env.ctx, on_day, thu, date(2026, 10, 22)) is None
    assert await rule(env.ctx, other, mon, date(2026, 10, 22)) is None


async def test_itmo_reminder_rule_follows_the_occurrence_of_a_series(db, clock):
    from planner.features.proactive import ProactiveFeature
    from planner.features.proactive.deadlines import due_deadlines

    env = await make_env(db, clock, features=[LinksFeature(), ProactiveFeature()])
    await his_days(env.ctx)
    await env.ctx.kv.set("deadline_offsets", [0])
    # A weekly Monday deadline that started long ago: the rule must look at the next Monday, not the first one.
    series = await add(env, "дз", type="deadline", topic="itmo", start=at(2026, 9, 7), all_day=True,
                       meta={"rrule": "FREQ=WEEKLY;BYDAY=MO"})
    assert [(i.id, left) for i, left in await due_deadlines(env.ctx, date(2026, 10, 22))] == [(series.id, 4)]
    assert await due_deadlines(env.ctx, date(2026, 10, 23)) == []


# --- gym ------------------------------------------------------------------------------


async def test_gym_plan_creates_recurring_event_until_goal(env):
    reply = await gym.create_plan(env.ctx, "вт,пт 19:30")
    assert reply == "💪 Тренировки: вт, пт в 19:30 до пт, 4 дек, первая — пт, 16 окт. В календаре."
    (plan,) = [i for i in await env.ctx.items.open_items("gym")]
    assert plan.status == ItemStatus.ACTIVE and plan.type == ItemType.EVENT
    assert plan.start_at == at(2026, 10, 16, 19, 30) and not plan.all_day
    assert plan.meta["rrule"] == "FREQ=WEEKLY;BYDAY=TU,FR;UNTIL=20261204T235959Z"
    ics = env.cal.events[plan.calendar_uid]
    assert "FREQ=WEEKLY" in ics and "BYDAY=TU,FR" in ics and "UNTIL=20261204T235959Z" in ics
    events = await env.cal.events_between(at(2026, 10, 19), at(2026, 10, 26))
    assert [e.start.day for e in events] == [20, 23]

    # a new plan replaces the old one; bad input is explained
    await gym.create_plan(env.ctx, "пн, чт в 8:00")
    (new_plan,) = await env.ctx.items.open_items("gym")
    assert new_plan.meta["rrule"].startswith("FREQ=WEEKLY;BYDAY=MO,TH;")
    assert (await env.ctx.items.get(plan.id)).status == ItemStatus.DROPPED
    assert "Не понял «завтрак»" in await gym.create_plan(env.ctx, "вт завтрак")


@pytest.mark.nonprod(evening_check=False)
async def test_gym_countdown_stats_and_training_done_on_recurring_plan(env):
    await gym.create_plan(env.ctx, "вт,пт 19:30")
    (plan,) = await env.ctx.items.open_items("gym")
    text, kb = await gym.overview(env.ctx)
    assert "До цели (пт, 4 дек): 49 дн." in text and "Неделя: 0 из 1 тренировок" in text
    assert "19:30 Тренировка" in text and kb.inline_keyboard[0][0].callback_data == "l:gym:done"

    await env.ctx.actions.done(plan.id)  # «Сделано» on the card of the series
    plan = await env.ctx.items.get(plan.id)
    assert plan.status == ItemStatus.ACTIVE  # the series keeps going
    rows = await env.ctx.db.fetchall("SELECT item_id, planned_for FROM plan_events WHERE kind = 'training_done'")
    assert [tuple(r) for r in rows] == [(plan.id, "2026-10-16")]
    assert await gym.week_stats(env.ctx, env.clock.today()) == (1, 1)
    assert await gym.mark_done(env.ctx) == "Сегодня уже отмечено"


async def test_gym_single_training_done_and_button(env):
    t = await add(env, "ноги", topic="gym", start=at(2026, 10, 15, 18))
    await env.ctx.actions.done(t.id)
    assert (await env.ctx.items.get(t.id)).status == ItemStatus.DONE
    row = await env.ctx.db.fetchone("SELECT item_id, planned_for FROM plan_events WHERE kind = 'training_done'")
    assert tuple(row) == (t.id, "2026-10-15")
    assert await gym.mark_done(env.ctx) == "Тренировка засчитана"  # today (no training planned)
    assert await gym.week_stats(env.ctx, env.clock.today()) == (2, 1)


async def test_gym_in_check_mode_counts_planned_trainings_that_have_come(env):
    # Trainings nobody marks «выполнена» still count: «Неделя: 0 из 3» and «Что помешало?» would be wrong.
    from datetime import timedelta

    from planner.services.agenda import trainings_done

    await env.ctx.kv.set("evening_check", True)
    await gym.create_plan(env.ctx, "вт,пт 19:30")  # Friday 16 Oct is today
    mon = date(2026, 10, 12)
    assert await gym.week_stats(env.ctx, env.clock.today()) == (1, 1)
    await gym.mark_done(env.ctx)  # a mark on a day already counted adds nothing
    assert await trainings_done(env.ctx, mon, mon + timedelta(days=7)) == 1
    await env.ctx.kv.set("evening_check", False)  # review mode: only marks
    assert await trainings_done(env.ctx, mon, mon + timedelta(days=7)) == 1


async def test_series_are_found_by_json_not_by_the_text_layout(env):
    # meta written without spaces after the colons (another json.dumps) must still read as a series / pending
    item = await add(env, "вода", type="task", start=at(2026, 10, 17), all_day=True)
    await env.ctx.db.execute("UPDATE items SET meta = ? WHERE id = ?",
                             ('{"rrule":"FREQ=WEEKLY;BYDAY=SA","calendar_pending":true}', item.id))
    assert [i.id for i in await env.ctx.items.recurring()] == [item.id]
    assert await env.ctx.items.calendar_pending_ids() == [item.id]
    await env.ctx.db.execute("UPDATE items SET meta = ? WHERE id = ?", ('{"source":"espn:7"}', item.id))
    assert [i.id for i in await env.ctx.items.by_meta("source", prefix="espn:")] == [item.id]
    assert await env.ctx.items.recurring() == [] and await env.ctx.items.by_meta("source", prefix="myitmo") == []


async def test_gym_morning_section_on_gym_days(env):
    tue, wed = date(2026, 10, 20), date(2026, 10, 21)
    text = await gym.morning_section(env.ctx, tue)
    assert text.split("\n") == ["💪 До цели (пт, 4 дек): 45 дн.", "Сегодня день тренировки, время не задано."]
    assert await gym.morning_section(env.ctx, wed) is None
    await gym.create_plan(env.ctx, "вт,пт 19:30")
    # today's training itself is listed by the proactive morning plan; the section adds only the countdown
    assert (await gym.morning_section(env.ctx, tue)).split("\n") == [
        "💪 До цели (пт, 4 дек): 45 дн."]
    assert "Сегодня день цели" in await gym.morning_section(env.ctx, date(2026, 12, 4))


async def test_itmo_morning_line_skips_classes_and_what_the_plan_already_shows(env):
    thu = date(2026, 10, 22)
    await add(env, "стата лаба 2", type="task", topic="itmo", subject="null", stage="do", start=at(2026, 12, 1))
    await add(env, "дз вычгем", type="deadline", topic="itmo", start=at(2026, 11, 24), all_day=True)
    soon = await add(env, "стату деф", type="deadline", topic="itmo", start=at(2026, 10, 23), all_day=True)
    block = await add(env, "разбор лаб", type="task", topic="itmo", start=at(2026, 10, 22, 14))
    await add(env, "вычгем (очно)", type="event", topic="itmo", start=at(2026, 10, 21, 10))  # a class
    line = await itmo.morning_section(env.ctx, thu, frozenset({soon.id, block.id}))  # in «Дедлайны», «Сегодня»
    assert line == "🎓 <b>Лабы:</b> дз вычгем · стата лаба 2"


async def test_morning_lab_line_never_repeats_what_the_plan_above_lists(db, clock):
    from planner.features.proactive import ProactiveFeature
    from planner.features.proactive.morning import build_morning

    env = await make_env(db, clock, features=[LinksFeature(), ProactiveFeature()], calendar=False)
    await his_days(env.ctx)
    thu = date(2026, 10, 22)
    await add(env, "стата лаба 2", type="task", topic="itmo", stage="do", start=at(2026, 12, 1))
    await add(env, "стату деф", type="deadline", topic="itmo", start=at(2026, 10, 25), all_day=True)  # 3 days on
    await add(env, "разбор лаб", type="task", topic="itmo", start=at(2026, 10, 22, 14))
    text = await build_morning(env.ctx, thu)
    assert "🎓 <b>Лабы:</b> стата лаба 2" in text
    assert text.count("стату деф") == 1 and text.count("разбор лаб") == 1
    assert "null" not in await itmo.overview(env.ctx)


async def test_gym_morning_section_is_quiet_after_the_goal_date(env):
    await gym.create_plan(env.ctx, "вт,пт 19:30")
    assert "день цели" in await gym.morning_section(env.ctx, date(2026, 12, 4))
    assert "цел" not in (await gym.morning_section(env.ctx, date(2026, 12, 8)) or "")  # goal behind: no countdown
    assert await gym.morning_section(env.ctx, date(2026, 12, 9)) is None  # wed: not a gym day


async def test_struck_occurrence_of_a_training_counts_for_its_own_day(env):
    from planner.services.bus import ItemEvent

    await gym.create_plan(env.ctx, "чт 19:30")  # Thu 15 Oct; today is Fri 16 Oct
    (plan,) = await env.ctx.items.open_items("gym")
    plan = plan.copy(start_at=at(2026, 10, 15, 19, 30))  # the series began on the last Thursday
    await gym.on_item_event(env.ctx, ItemEvent("occurrence_done", plan))
    row = await env.ctx.db.fetchone("SELECT planned_for FROM plan_events WHERE kind = 'training_done'")
    assert row["planned_for"] == "2026-10-15"
