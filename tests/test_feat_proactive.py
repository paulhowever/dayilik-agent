"""Proactive feature: morning plan, deadline reminders, evening review, buttons, jobs and limits."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from icalendar import Calendar, Event

from planner.features.base import JobSpec
from planner.features.proactive import ProactiveFeature
from planner.features.proactive.buttons import press
from planner.features.proactive.common import Target
from planner.features.proactive.deadlines import run_deadlines
from planner.features.proactive.evening import rollover_unanswered, run_evening
from planner.features.proactive.morning import build_morning, run_morning
from planner.features.proactive.weekly import run_weekly
from planner.models import Item, ItemStatus, ItemType
from planner.settings import DEFAULT_SETTINGS
from planner.scheduler import parse_schedule
from tests.fakes import CHAT, make_env

MSK = ZoneInfo("Europe/Moscow")
FRI = date(2026, 10, 16)


def at(day: date, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(day, time(hh, mm), tzinfo=MSK)


async def add(env, title, day=None, *, type=ItemType.TASK, topic="summary", hour=None, subject=None, stage=None,
              accept=True, **meta):
    start = (at(day, hour) if hour is not None else at(day, 0)) if day else None
    draft = Item(type=type, title=title, topic=topic, subject=subject, stage=stage, start_at=start,
                 all_day=day is not None and hour is None, meta=dict(meta))
    (item,) = await env.ctx.actions.propose([draft])
    return await env.ctx.actions.accept(item.id) if accept else item


@pytest.fixture
async def env(db, clock):
    return await make_env(db, clock, features=[ProactiveFeature()])


# --- morning ------------------------------------------------------------------------------------

def _external_event(uid, summary, start, end):
    cal = Calendar()
    cal.add("prodid", "-//test//RU")
    cal.add("version", "2.0")
    ev = Event()
    ev.add("uid", uid)
    ev.add("summary", summary)
    ev.add("dtstamp", start)
    ev.add("dtstart", start)
    ev.add("dtend", end)
    cal.add_component(ev)
    cal.add_missing_timezones()
    return cal.to_ical().decode()


async def test_morning_plan_sections(env):
    env.clock.set(at(FRI, 8, 30))
    await add(env, "созвон", FRI, type=ItemType.EVENT, hour=15)
    await add(env, "купить скотч", FRI)
    await add(env, "лаба 3 вычгем", FRI, type=ItemType.DEADLINE)
    await add(env, "кр стата", FRI + timedelta(days=3), type=ItemType.DEADLINE)
    await add(env, "курсач", FRI + timedelta(days=4), type=ItemType.DEADLINE)  # beyond 3 days
    await add(env, "тренировка", FRI, type=ItemType.EVENT, topic="gym", hour=19)
    await add(env, "идея", FRI, type=ItemType.NOTE)
    env.cal.events["ext-1"] = _external_event("ext-1", "пара матан", at(FRI, 10), at(FRI, 11, 30))

    async def itmo_day(ctx, day, shown):
        assert day == FRI and shown
        return "<b>ИТМО-день</b>\n• лаба 2 (сделать)"

    async def nothing(ctx, day, shown):
        return None

    async def broken(ctx, day, shown):
        raise RuntimeError("boom")

    env.ctx.morning_sections += [nothing, broken, itmo_day]

    msg_id = await run_morning(env.ctx)
    text = env.tg.messages[msg_id].text
    assert env.tg.messages[msg_id].thread_id == 10
    assert text.startswith("☀️ <b>План на пт, 16 окт</b>")
    today_block, deadlines_block, gym_block, itmo_block = text.split("\n\n")[1:]
    assert today_block.splitlines() == ["<b>Сегодня</b>", "• купить скотч", "• 10:00 пара матан", "• 15:00 созвон"]
    assert deadlines_block.splitlines() == [
        "<b>Дедлайны</b>", "• лаба 3 вычгем — сегодня", "• кр стата — через 3 дн., пн, 19 окт · пора повторять",
    ]
    assert gym_block.splitlines() == ["<b>Тренировка</b>", "• 19:00 тренировка"]
    assert itmo_block == "<b>ИТМО-день</b>\n• лаба 2 (сделать)"
    assert "курсач" not in text and "идея" not in text
    log = await env.ctx.db.fetchall("SELECT kind, sent FROM proactive_log")
    assert [tuple(r) for r in log] == [("morning", 1)]


async def test_morning_says_time_to_revise_for_a_test_event(env):
    """A test (кр) is an event: «пора повторять» a week before, no «Дедлайны» post, no «Сделано»."""
    env.clock.set(at(FRI, 8, 30))
    await add(env, "КР по вычгему на практике", FRI + timedelta(days=7), type=ItemType.EVENT)
    text = await build_morning(env.ctx, FRI)
    assert text is not None
    assert "КР по вычгему на практике" in text and "Пора повторять" in text
    assert "<b>Дедлайны</b>" not in text
    sent = await run_deadlines(env.ctx)
    assert not sent and not env.tg.messages


async def test_morning_without_calendar_uses_items(db, clock):
    env = await make_env(db, clock, features=[ProactiveFeature()], calendar=False)
    await add(env, "созвон", FRI, type=ItemType.EVENT, hour=11)
    await add(env, "купить скотч", FRI)
    await add(env, "дз", FRI, type=ItemType.DEADLINE)
    msg_id = await run_morning(env.ctx)
    text = env.tg.messages[msg_id].text
    assert "<b>Сегодня</b>\n• купить скотч\n• 11:00 созвон" in text
    assert "• дз — сегодня" in text and text.count("дз") == 1


async def test_morning_empty_is_silent_but_today_command_answers(env):
    assert await run_morning(env.ctx) is None
    assert env.tg.sent == []
    msg_id = await run_morning(env.ctx, Target(chat_id=CHAT, thread_id=40, reply_to=7))
    sent = env.tg.messages[msg_id]
    assert sent.text == "На сегодня в плане пусто." and sent.thread_id == 40 and sent.reply_to == 7
    assert await env.ctx.notifier.sent_today() == 0  # a command reply is not a proactive message


# --- deadlines ----------------------------------------------------------------------------------

async def test_deadline_offsets_merge_into_one_message(env):
    env.clock.set(at(FRI, 9))
    dz = await add(env, "дз матан", FRI, type=ItemType.DEADLINE)
    lab = await add(env, "лаба 2", FRI + timedelta(days=1), type=ItemType.DEADLINE)
    kr1 = await add(env, "кр матан", FRI + timedelta(days=1), type=ItemType.DEADLINE)
    kr3 = await add(env, "кр по стате", FRI + timedelta(days=3), type=ItemType.DEADLINE)
    kr7 = await add(env, "тест", FRI + timedelta(days=7), type=ItemType.DEADLINE, subject="контрольная по вычгему")
    await add(env, "эссе", FRI + timedelta(days=2), type=ItemType.DEADLINE)
    await add(env, "проект", FRI + timedelta(days=5), type=ItemType.DEADLINE)
    await add(env, "не принят", FRI + timedelta(days=3), type=ItemType.DEADLINE, accept=False)
    await add(env, "задача", FRI + timedelta(days=3))

    msg_id = await run_deadlines(env.ctx)
    assert len(env.tg.sent) == 1
    msg = env.tg.messages[msg_id]
    assert msg.text.splitlines() == [
        "⏰ <b>Дедлайны</b>",
        "1. <b>дз матан</b> — пт, 16 окт, сегодня",
        "2. <b>лаба 2</b> — сб, 17 окт, завтра",
        "3. <b>кр матан</b> — сб, 17 окт, завтра",
        "4. <b>кр по стате</b> — пн, 19 окт, через 3 дн. · пора повторять",
        "5. <b>тест</b> — пт, 23 окт, через 7 дн. · пора повторять",
    ]
    rows = msg.kb.inline_keyboard
    assert [b.callback_data for b in rows[0]] == [f"p:done:{dz.id}", f"p:snz:{dz.id}:1", f"p:snz:{dz.id}:3"]
    assert [b.text for b in rows[3]] == ["4: Сделано", "4: Завтра", "4: +3 дн"]
    assert {r[0].callback_data for r in rows} == {f"p:done:{i.id}" for i in (dz, lab, kr1, kr3, kr7)}


async def test_deadline_buttons_done_and_snooze(env):
    env.clock.set(at(FRI, 9))
    essay = await add(env, "эссе", FRI + timedelta(days=3), type=ItemType.DEADLINE)
    other = await add(env, "дз", FRI, type=ItemType.DEADLINE)
    msg_id = await run_deadlines(env.ctx)

    assert await press(env.ctx, f"p:snz:{essay.id}:1", chat_id=CHAT, msg_id=msg_id) == "Напомню сб, 17 окт"
    msg = env.tg.messages[msg_id]
    assert "эссе</b> — пн, 19 окт, через 3 дн. — 🔔 напомню сб, 17 окт" in msg.text
    assert {b.callback_data.split(":")[2] for row in msg.kb.inline_keyboard for b in row} == {str(other.id)}
    assert await press(env.ctx, f"p:snz:{essay.id}:1", chat_id=CHAT, msg_id=msg_id) == "Уже отмечено"

    assert await press(env.ctx, f"p:done:{other.id}", chat_id=CHAT, msg_id=msg_id) == "Отмечено"
    assert (await env.ctx.items.get(other.id)).status == ItemStatus.DONE
    assert env.tg.messages[msg_id].kb is None  # everything answered

    # Saturday: 2 days left is not an offset, but the snooze brings it back
    env.clock.set(at(FRI + timedelta(days=1), 9))
    sat_id = await run_deadlines(env.ctx)
    assert "эссе</b> — пн, 19 окт, через 2 дн." in env.tg.messages[sat_id].text
    # +3 days from Saturday is after the deadline: the reminder still comes, marked overdue
    await press(env.ctx, f"p:snz:{essay.id}:3", chat_id=CHAT, msg_id=sat_id)
    env.clock.set(at(FRI + timedelta(days=4), 9))
    tue_id = await run_deadlines(env.ctx)
    assert "просрочен на 1 дн." in env.tg.messages[tue_id].text
    assert await press(env.ctx, "p:done:99999", chat_id=CHAT, msg_id=None) == "Пункт не найден"


async def test_reminder_rules_override_offsets(env):
    env.clock.set(at(FRI, 9))
    for title, days in (("A", 3), ("B", 2), ("C", 1), ("D", 0)):
        await add(env, title, FRI + timedelta(days=days), type=ItemType.DEADLINE)
    seen = []

    async def first(ctx, item, due, today):
        seen.append((item.title, due, today))
        return {"A": False, "B": True}.get(item.title)

    async def second(ctx, item, due, today):
        return {"A": True, "C": False}.get(item.title)

    env.ctx.reminder_rules += [first, second]
    msg_id = await run_deadlines(env.ctx)
    text = env.tg.messages[msg_id].text
    assert "<b>B</b>" in text and "<b>D</b>" in text  # B forced by a rule, D by the default offset rule
    assert "<b>A</b>" not in text and "<b>C</b>" not in text  # first non-None verdict wins
    assert ("A", FRI + timedelta(days=3), FRI) in seen


async def test_recurring_deadline_counts_from_next_occurrence(env):
    env.clock.set(at(FRI, 9))
    await env.ctx.kv.set("deadline_offsets", ["junk", 3])  # a typo in /settings must not break the job
    bill = await add(env, "оплата интернета", date(2026, 9, 19), type=ItemType.DEADLINE,
                     rrule="FREQ=MONTHLY;BYMONTHDAY=19")
    msg_id = await run_deadlines(env.ctx)
    assert "<b>оплата интернета</b> — пн, 19 окт, через 3 дн." in env.tg.messages[msg_id].text
    assert env.tg.messages[msg_id].buttons()[0] == f"p:done:{bill.id}"


async def test_deadlines_respect_mute(env):
    await add(env, "дз", FRI, type=ItemType.DEADLINE)
    await env.ctx.mutes.mute("summary", None)
    assert await run_deadlines(env.ctx) is None
    row = await env.ctx.db.fetchone("SELECT kind, sent, reason FROM proactive_log")
    assert tuple(row) == ("deadlines", 0, "muted")


# --- evening review -----------------------------------------------------------------------------

@pytest.mark.nonprod(evening_check=False)
async def test_evening_review_buttons(env):
    env.clock.set(at(FRI, 22))
    dz = await add(env, "дз", FRI)
    call = await add(env, "созвон", FRI, type=ItemType.EVENT, hour=15)
    lab = await add(env, "лаба", FRI, type=ItemType.DEADLINE)
    await add(env, "завтрашнее", FRI + timedelta(days=1))
    await add(env, "идея", FRI, type=ItemType.NOTE)
    await add(env, "зал", FRI, type=ItemType.EVENT, topic="gym", rrule="FREQ=WEEKLY;BYDAY=FR")
    done_already = await add(env, "закрыто", FRI)
    await env.ctx.actions.done(done_already.id)

    msg_id = await run_evening(env.ctx)
    msg = env.tg.messages[msg_id]
    assert msg.text.splitlines() == [
        "🌙 <b>Разбор дня, пт, 16 окт</b>", "Что сделано, что переносим?",
        "1. дз", "2. лаба (дедлайн)", "3. 15:00 созвон",
    ]
    assert [b.callback_data for b in msg.kb.inline_keyboard[0]] == [f"p:done:{dz.id}", f"p:tmr:{dz.id}",
                                                                    f"p:drop:{dz.id}"]
    assert [b.text for b in msg.kb.inline_keyboard[2]] == ["3: Сделано", "3: На завтра", "3: Снять"]

    assert await press(env.ctx, f"p:done:{dz.id}", chat_id=CHAT, msg_id=msg_id) == "Отмечено"
    assert await press(env.ctx, f"p:tmr:{call.id}", chat_id=CHAT, msg_id=msg_id) == "Перенёс на завтра"
    assert await press(env.ctx, f"p:drop:{lab.id}", chat_id=CHAT, msg_id=msg_id) == "Снято"
    assert (await env.ctx.items.get(dz.id)).status == ItemStatus.DONE
    moved = await env.ctx.items.get(call.id)
    assert moved.start_at == at(FRI + timedelta(days=1), 15)  # same time, next day
    assert (await env.ctx.items.get(lab.id)).status == ItemStatus.DROPPED
    msg = env.tg.messages[msg_id]
    assert "1. дз — ✔️ сделано" in msg.text and "2. лаба (дедлайн) — ✖️ снято" in msg.text
    assert "3. 15:00 созвон — ➡️ на сб, 17 окт" in msg.text
    assert msg.kb is None

    # double clicks do nothing
    assert await press(env.ctx, f"p:tmr:{call.id}", chat_id=CHAT, msg_id=msg_id) == "Уже отмечено"
    assert await press(env.ctx, f"p:tmr:{call.id}", chat_id=CHAT, msg_id=None) == "Перенёс на завтра"
    assert (await env.ctx.items.get(call.id)).start_at == at(FRI + timedelta(days=1), 15)
    kinds = [r["kind"] for r in await env.ctx.plan_events.since(at(FRI, 0))]
    assert kinds.count("rolled_over") == 1 and "day_closed" in kinds and "dropped" in kinds


async def test_evening_done_advances_study_stage(env):
    env.clock.set(at(FRI, 22))
    lab = await add(env, "лаба 2 вычгем", FRI, topic="itmo", stage="do")
    msg_id = await run_evening(env.ctx)
    assert await press(env.ctx, f"p:done:{lab.id}", chat_id=CHAT, msg_id=msg_id) == "Стадия: задефать"
    assert (await env.ctx.items.get(lab.id)).stage == "defend"
    assert "➡️ дальше: задефать" in env.tg.messages[msg_id].text


@pytest.mark.nonprod(evening_check=False)
async def test_unanswered_item_rolls_once_then_bot_asks(env):
    env.clock.set(at(FRI, 22))
    x = await add(env, "позвонить в деканат", FRI)
    answered = await add(env, "дз", FRI)
    first = await run_evening(env.ctx)
    await press(env.ctx, f"p:done:{answered.id}", chat_id=CHAT, msg_id=first)

    # Saturday evening: no answer for x -> moved to Saturday once, by the bot
    sat = FRI + timedelta(days=1)
    env.clock.set(at(sat, 22))
    second = await run_evening(env.ctx)
    item = await env.ctx.items.get(x.id)
    assert item.start_at.date() == sat and item.meta["rolled_over"] == 1
    assert env.tg.messages[second].text.splitlines()[2] == "• позвонить в деканат <i>(перенесено без ответа)</i>"
    assert [e.actor for e in await env.ctx.journal.for_item(x.id)][-1] == "bot"
    events = [r for r in await env.ctx.plan_events.since(at(FRI, 0)) if r["kind"] == "rolled_over"]
    assert [(e["item_id"], e["planned_for"]) for e in events] == [(x.id, "2026-10-16")]

    # Sunday evening: unanswered again -> not moved, asked instead
    sun = FRI + timedelta(days=2)
    env.clock.set(at(sun, 22))
    third = await run_evening(env.ctx)
    assert (await env.ctx.items.get(x.id)).start_at.date() == sat
    lines = env.tg.messages[third].text.splitlines()
    assert lines[-2:] == ["<b>Висит второй день, что делаем?</b>", "• позвонить в деканат — с сб, 17 окт"]
    assert [b.callback_data for b in env.tg.messages[third].kb.inline_keyboard[0]] == [
        f"p:done:{x.id}", f"p:tmr:{x.id}", f"p:drop:{x.id}"]

    # «На завтра» on the stuck item lands it on Monday (tomorrow), not on Sunday
    await press(env.ctx, f"p:tmr:{x.id}", chat_id=CHAT, msg_id=third)
    assert (await env.ctx.items.get(x.id)).start_at.date() == sun + timedelta(days=1)

    # the question is asked once: Monday evening without an answer is quiet about it
    env.clock.set(at(sun + timedelta(days=2), 22))
    assert await rollover_unanswered(env.ctx) == []


@pytest.mark.nonprod(evening_check=False)
async def test_morning_job_rolls_last_evening_into_today(env):
    env.clock.set(at(FRI, 22))
    x = await add(env, "купить кабель", FRI)
    await run_evening(env.ctx)
    env.clock.set(at(FRI + timedelta(days=1), 8, 30))
    msg_id = await run_morning(env.ctx)
    assert (await env.ctx.items.get(x.id)).start_at.date() == FRI + timedelta(days=1)
    assert "• купить кабель" in env.tg.messages[msg_id].text
    # the evening job the same day does not move it again
    env.clock.set(at(FRI + timedelta(days=1), 22))
    await run_evening(env.ctx)
    assert (await env.ctx.items.get(x.id)).start_at.date() == FRI + timedelta(days=1)


@pytest.mark.nonprod(evening_check=False)
async def test_mood_buttons_when_enabled(env):
    env.clock.set(at(FRI, 22))
    assert await run_evening(env.ctx) is None  # nothing open, mood off -> silence
    await env.ctx.kv.set("ask_mood", True)
    msg_id = await run_evening(env.ctx)
    msg = env.tg.messages[msg_id]
    assert "Открытых пунктов на сегодня нет." in msg.text and "Как прошёл день?" in msg.text
    assert [b.callback_data for b in msg.kb.inline_keyboard[-1]] == [f"p:mood:{n}:20261016" for n in range(1, 6)]

    assert await press(env.ctx, "p:mood:4", chat_id=CHAT, msg_id=msg_id) == "Оценка 4 записана"
    assert "Оценка дня: 4" in env.tg.messages[msg_id].text and env.tg.messages[msg_id].kb is None
    env.clock.set(at(FRI + timedelta(days=1), 0, 10))  # after midnight it still rates Friday
    await press(env.ctx, "p:mood:5", chat_id=CHAT, msg_id=msg_id)
    rows = await env.ctx.db.fetchall("SELECT day, score FROM day_scores")
    assert [tuple(r) for r in rows] == [("2026-10-16", 5)]
    assert await press(env.ctx, "p:mood:9", chat_id=CHAT, msg_id=msg_id) == "Кнопка устарела"


async def test_mood_row_follows_items(env):
    env.clock.set(at(FRI, 22))
    await env.ctx.kv.set("ask_mood", True)
    item = await add(env, "дз", FRI)
    msg_id = await run_evening(env.ctx)
    rows = env.tg.messages[msg_id].kb.inline_keyboard
    assert rows[0][0].callback_data == f"p:done:{item.id}" and rows[-1][0].callback_data == "p:mood:1:20261016"
    await press(env.ctx, f"p:done:{item.id}", chat_id=CHAT, msg_id=msg_id)
    assert [r[0].callback_data for r in env.tg.messages[msg_id].kb.inline_keyboard] == ["p:mood:1:20261016"]


# --- jobs and limits ----------------------------------------------------------------------------

async def test_jobs_use_schedule_settings(env):
    jobs = [j for j in ProactiveFeature().jobs() if j.id != "proactive.vault_out"]  # hourly (test_vault_out)
    assert all(isinstance(j, JobSpec) for j in jobs)
    assert {j.id: j.schedule_setting for j in jobs} == {
        "proactive.morning": "morning_time", "proactive.deadlines": "deadlines_time",
        "proactive.evening": "evening_time", "proactive.weekly": "weekly_time", "proactive.monthly": "monthly_time",
    }
    for job in jobs:
        assert job.schedule_setting in DEFAULT_SETTINGS
        parse_schedule(await env.ctx.kv.get(job.schedule_setting))
        await job.func(env.ctx)  # nothing planned: every job runs and stays silent
    assert env.tg.sent == []
    assert ProactiveFeature().help()


@pytest.mark.nonprod(plan_source="pin")
async def test_daily_limit_holds_across_all_jobs(env):
    sun = FRI + timedelta(days=2)
    env.clock.set(at(sun, 8))
    await add(env, "дз", sun)
    await add(env, "лаба", sun, type=ItemType.DEADLINE)
    await add(env, "созвон", sun + timedelta(days=2), type=ItemType.EVENT, hour=15)
    assert await env.ctx.notifier.send("other", "сообщение 1")
    assert await env.ctx.notifier.send("other", "сообщение 2")

    env.clock.set(at(sun, 8, 30))
    assert await run_morning(env.ctx)
    env.clock.set(at(sun, 9))
    assert await run_deadlines(env.ctx)
    env.clock.set(at(sun, 18))
    summary_id, draft_id = await run_weekly(env.ctx)
    assert summary_id and draft_id  # two messages, both counted
    assert await env.ctx.notifier.send("other", "сообщение 3") is None  # the seventh ordinary one is dropped
    env.clock.set(at(sun, 22))
    assert await run_evening(env.ctx)  # the evening check is never cut by the limit
    assert await env.ctx.notifier.sent_today() == 7 and len(env.tg.sent) == 7
    log = await env.ctx.db.fetchall("SELECT kind, sent, reason FROM proactive_log ORDER BY id")
    assert [r["kind"] for r in log if r["sent"]] == ["other", "other", "morning", "deadlines", "weekly", "weekly",
                                                     "evening"]
    assert ("other", 0, "daily_limit") in [tuple(r) for r in log]


async def test_scheduled_deadlines_skip_what_the_morning_listed(env):
    await add(env, "дз завтра", FRI + timedelta(days=1), type=ItemType.DEADLINE)
    await add(env, "курсач", FRI + timedelta(days=7), type=ItemType.DEADLINE)
    msg_id = await run_deadlines(env.ctx, skip_morning=True)
    text = env.tg.messages[msg_id].text
    assert "курсач" in text and "дз завтра" not in text


async def test_monthly_digest_picture_and_caption(env):
    from planner.features.proactive.monthly import build_monthly, caption, gather, run_monthly

    for n, day in enumerate((2, 2, 3, 5, 6, 6, 6)):
        item = await add(env, f"дело {n}", date(2026, 10, day))
        env.clock.set(at(date(2026, 10, day), 20))
        await env.ctx.actions.done(item.id)
        await env.ctx.db.execute("UPDATE plan_events SET ts = ? WHERE item_id = ?",
                                 (at(date(2026, 10, day), 20).isoformat(), item.id))
    await add(env, "не успел", date(2026, 10, 7))
    env.clock.set(at(date(2026, 11, 1), 12))
    m = await gather(env.ctx, date(2026, 10, 1))
    assert m.closed == 7 and m.carried == 1 and m.best_day == 6 and m.done[5] == 3
    text = caption(m)
    assert "Октябрь в цифрах" in text and "Закрыто <b>7</b> пунктов, в срок 7 из 8 (88%)" in text
    assert "Лучший день — <b>06.10</b>" in text and "В ноябрь переходит: 1" in text
    picture, _ = await build_monthly(env.ctx, date(2026, 10, 1))
    assert picture.startswith(b"\x89PNG")
    assert await run_monthly(env.ctx) and env.tg.photos  # the 1st: sent
    env.clock.set(at(date(2026, 11, 2), 12))
    assert await run_monthly(env.ctx) is None  # any other day: nothing


async def test_empty_month_sends_nothing(env):
    from planner.features.proactive.monthly import run_monthly

    env.clock.set(at(date(2026, 11, 1), 12))
    assert await run_monthly(env.ctx) is None and env.tg.photos == []


async def test_monthly_digest_never_counts_docs_or_notes(env):
    from planner.features.proactive.monthly import caption, gather

    for topic in ("docs", "me", "itmo"):
        item = await add(env, f"пункт {topic}", date(2026, 10, 20), topic=topic)
        env.clock.set(at(date(2026, 10, 20), 20))
        await env.ctx.actions.done(item.id)
    env.clock.set(at(date(2026, 11, 1), 12))
    m = await gather(env.ctx, date(2026, 10, 1))
    assert m.closed == 1 and set(m.closed_by_topic) == {"itmo"}
    assert "docs" not in caption(m) and m.tracked_from == date(2026, 10, 20)


async def test_the_scheduled_morning_brings_a_sticker(env):
    env.tg.sticker_sets["hotcherry"] = ["S1"]
    await env.ctx.kv.set("ping_stickers", "hotcherry")
    await add(env, "дз", FRI)
    assert await run_morning(env.ctx)
    assert env.tg.stickers and env.tg.stickers[0][0] == "S1"


async def test_done_on_a_monthly_deadline_marks_the_occurrence_not_the_series(env):
    from planner.features.proactive import buttons
    from planner.features.proactive.deadlines import due_deadlines

    item = await add(env, "оплата интернета", FRI + timedelta(days=1), type=ItemType.DEADLINE, rrule="FREQ=MONTHLY")
    answer, note, _ = await buttons._apply(env.ctx, "done", item.id, None)
    assert answer == "done" and "17 окт" in note
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.ACTIVE  # the series lives on
    assert all(i.id != item.id for i, _ in await due_deadlines(env.ctx, FRI + timedelta(days=1)))
    nxt = await due_deadlines(env.ctx, date(2026, 11, 17))
    assert any(i.id == item.id and left == 0 for i, left in nxt)  # next month it is due again


# --- regressions --------------------------------------------------------------------------------

async def test_double_tap_advances_a_stage_once(env):
    import asyncio

    env.clock.set(at(FRI, 22))
    lab = await add(env, "лаба 2 вычгем", FRI, topic="itmo", stage="do")
    msg_id = await run_evening(env.ctx)
    data = f"p:done:{lab.id}"
    toasts = await asyncio.gather(*(press(env.ctx, data, chat_id=CHAT, msg_id=msg_id) for _ in range(2)))
    assert sorted(toasts) == ["Стадия: задефать", "Уже отмечено"]
    assert (await env.ctx.items.get(lab.id)).stage == "defend"


async def test_button_on_an_inaccessible_message_keeps_its_id(env):
    from aiogram.types import CallbackQuery, Chat, InaccessibleMessage, User

    from planner.features.proactive.handlers import pressed_on

    old = InaccessibleMessage(chat=Chat(id=-100500, type="supergroup"), message_id=77)
    query = CallbackQuery(id="1", from_user=User(id=1, is_bot=False, first_name="P"), chat_instance="c",
                          message=old, data="p:mood:3")
    assert pressed_on(query, env.ctx) == (-100500, 77)


async def test_deadline_offset_beyond_thirty_days_fires(env):
    env.clock.set(at(FRI, 9))
    await env.ctx.kv.set("deadline_offsets", [45])
    await add(env, "диплом", FRI + timedelta(days=45), type=ItemType.DEADLINE)
    msg_id = await run_deadlines(env.ctx)
    assert msg_id and "диплом" in env.tg.messages[msg_id].text


async def test_mood_held_by_quiet_hours_rates_the_reviewed_day(env):
    await env.ctx.kv.set("ask_mood", True)
    env.clock.set(at(FRI, 23, 45))
    assert await run_evening(env.ctx) is None  # quiet hours: into the outbox, no prompt row
    env.clock.set(at(FRI + timedelta(days=1), 9))
    assert await env.ctx.notifier.flush_outbox() == 1
    data = env.tg.sent[-1].kb.inline_keyboard[-1][3].callback_data
    assert await press(env.ctx, data, chat_id=CHAT, msg_id=env.tg.sent[-1].msg_id) == "Оценка 4 записана"
    rows = await env.ctx.db.fetchall("SELECT day, score FROM day_scores")
    assert [tuple(r) for r in rows] == [("2026-10-16", 4)]


async def test_scheduled_deadlines_keep_near_ones_when_no_morning_went_out(env):
    from planner.features.proactive.feature import deadlines_job, morning_job

    env.clock.set(at(FRI, 10, 5))
    await add(env, "дз завтра", FRI + timedelta(days=1), type=ItemType.DEADLINE)
    await deadlines_job(env.ctx)  # no morning plan today (muted, failed, ...): nothing is left out
    assert "дз завтра" in env.tg.sent[-1].text
    env.clock.set(at(FRI + timedelta(days=1), 8, 30))
    await morning_job(env.ctx)
    env.clock.set(at(FRI + timedelta(days=1), 10, 5))
    sent = len(env.tg.sent)
    await deadlines_job(env.ctx)  # the morning listed it: not sent a second time
    assert len(env.tg.sent) == sent


async def test_the_owners_morning_job_is_his_as_before_and_today_is_no_morning(env):
    """The one-morning-a-day marker holds back a guest's job only (tests/integration/test_first_morning.py): the
    owner's job sends each time it runs, as before; a /today answer never marks the day."""
    from planner.features.proactive.feature import morning_job
    from planner.features.proactive.morning import MORNING_DAY

    sat = FRI + timedelta(days=1)
    await add(env, "созвон", FRI, type=ItemType.EVENT, hour=15)
    await add(env, "лаба", sat)
    env.clock.set(at(FRI, 8, 0))
    await run_morning(env.ctx, Target(chat_id=CHAT, thread_id=None))  # /today answers; it is no morning of the day
    assert await env.ctx.kv.get(MORNING_DAY) is None
    sent = len(env.tg.sent)
    env.clock.set(at(FRI, 8, 30))
    await morning_job(env.ctx)
    assert len(env.tg.sent) == sent + 1 and env.tg.sent[-1].text.startswith("☀️")
    assert await env.ctx.kv.get(MORNING_DAY) == FRI.isoformat()
    env.clock.set(at(FRI, 9, 0))
    await morning_job(env.ctx)  # a second run of his day (a changed morning_time): a morning, as it was
    assert len(env.tg.sent) == sent + 2
    env.clock.set(at(sat, 8, 30))
    await morning_job(env.ctx)
    assert len(env.tg.sent) == sent + 3 and "сб, 17 окт" in env.tg.sent[-1].text


async def test_reopened_item_is_open_not_closed_in_the_month(env):
    from planner.features.proactive.monthly import gather

    item = await add(env, "дело", date(2026, 10, 5))
    env.clock.set(at(date(2026, 10, 5), 20))
    await env.ctx.actions.done(item.id)
    await env.ctx.actions.update(item.id, action="reopen", status=ItemStatus.ACTIVE)
    env.clock.set(at(date(2026, 11, 1), 12))
    m = await gather(env.ctx, date(2026, 10, 1))
    assert m.closed == 0 and m.carried == 1


async def _market_tables(env):
    await env.ctx.db.execute(
        "CREATE TABLE portfolio_positions (key TEXT PRIMARY KEY, qty REAL NOT NULL, avg_price REAL)")
    await env.ctx.db.execute("CREATE TABLE market_history (key TEXT, day TEXT, price REAL, PRIMARY KEY (key, day))")


async def test_monthly_portfolio_counts_only_shares_and_comes_with_imoex(env):
    from planner.features.proactive.monthly import _series

    await _market_tables(env)
    await env.ctx.db.execute("INSERT INTO portfolio_positions (key, qty) VALUES ('share:SBER', 10), ('crypto:BTC', 1)")
    for key, day, price in (("share:SBER", "2026-10-01", 300), ("share:SBER", "2026-10-31", 330),
                            ("crypto:BTC", "2026-10-01", 60000), ("crypto:BTC", "2026-10-31", 30000),
                            ("index:IMOEX", "2026-10-01", 3000), ("index:IMOEX", "2026-10-15", 3030),
                            ("index:IMOEX", "2026-10-31", 3060)):
        await env.ctx.db.execute("INSERT INTO market_history VALUES (?, ?, ?)", (key, day, price))
    portfolio, imoex = await _series(env.ctx, date(2026, 10, 1), date(2026, 11, 1))
    assert [d for d, _ in portfolio] == [1, 31] and round(portfolio[-1][1], 1) == 10.0
    assert [d for d, _ in imoex] == [1, 15, 31] and round(imoex[-1][1], 1) == 2.0


async def test_monthly_without_positions_has_only_imoex(env):
    from planner.features.proactive.monthly import _series

    await _market_tables(env)
    for day, price in (("2026-10-01", 3000), ("2026-10-31", 3060)):
        await env.ctx.db.execute("INSERT INTO market_history VALUES ('index:IMOEX', ?, ?)", (day, price))
    portfolio, imoex = await _series(env.ctx, date(2026, 10, 1), date(2026, 11, 1))
    assert portfolio == [] and round(imoex[-1][1], 1) == 2.0


async def test_monthly_series_without_the_markets_tables_is_empty(env):
    from planner.features.proactive.monthly import _series

    assert await _series(env.ctx, date(2026, 10, 1), date(2026, 11, 1)) == ([], [])


def test_monthly_caption_puts_imoex_next_to_the_portfolio():
    from planner.features.proactive.monthly import Month, caption

    m = Month(date(2026, 10, 1), 31, [1] * 31, [1] * 31, portfolio=[(1, 0.0), (31, 2.5)], imoex=[(1, 0.0), (31, -0.9)])
    assert "Портфель: +2,5% за месяц · IMOEX −0,9%" in caption(m)
    m.portfolio = []
    assert "IMOEX: −0,9% за месяц" in caption(m)


async def test_monthly_digest_goes_through_the_notifier_rules(env):
    from planner.features.proactive.monthly import run_monthly

    item = await add(env, "дело", date(2026, 10, 5))
    env.clock.set(at(date(2026, 10, 5), 20))
    await env.ctx.actions.done(item.id)
    env.clock.set(at(date(2026, 11, 1), 12))
    await env.ctx.mutes.mute("summary", None)
    assert await run_monthly(env.ctx) is None and env.tg.photos == []
    await env.ctx.mutes.unmute("summary")
    assert await run_monthly(env.ctx)
    log = await env.ctx.db.fetchall("SELECT kind, sent, reason FROM proactive_log ORDER BY id")
    assert [tuple(r) for r in log] == [("monthly", 0, "muted"), ("monthly", 1, None)]


def test_stage_label_known_and_unknown():
    from planner.models import stage_label

    assert stage_label("defend") == "задефать" and stage_label("weird") == "weird"


async def test_usage_the_scheduled_morning_and_evening_are_noted_only_when_sent(env):
    from planner.features.proactive.feature import evening_job, morning_job

    await morning_job(env.ctx)  # an empty plan is not sent
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM usage_events") == 0
    await add(env, "лаба", date(2026, 10, 18))
    env.clock.set(at(date(2026, 10, 18), 10))
    await morning_job(env.ctx)
    await evening_job(env.ctx)
    rows = await env.ctx.db.fetchall("SELECT kind, key FROM usage_events ORDER BY id")
    assert [(r["kind"], r["key"]) for r in rows][0] == ("brief", "morning")


async def test_a_restart_just_before_the_morning_gives_one_morning_not_two(env):
    """Restarted at 08:29:30; the cron run at 08:30 is still building the plan when the
    start's catch-up comes (a minute after the start) and finds no proactive_log row yet — it must not send a second
    morning."""
    import asyncio

    (spec,) = [j for j in ProactiveFeature().jobs() if j.id == "proactive.morning"]
    await add(env, "лаба", FRI)
    env.clock.set(at(FRI, 8, 30))
    await asyncio.gather(spec.func(env.ctx), spec.after_start(env.ctx))
    assert [s.text.startswith("☀️") for s in env.tg.sent].count(True) == 1
