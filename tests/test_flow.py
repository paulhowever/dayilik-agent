"""End-to-end scenarios against fakes (the main ones)."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from planner.llm.base import BudgetExceeded, LLMError
from planner.models import ItemStatus, ItemType
from tests.fakes import CHAT, default_parse_item, make_env, make_msg

MSK = ZoneInfo("Europe/Moscow")


@pytest.fixture
async def env(db, clock):
    return await make_env(db, clock)


async def _items(env, msg_id=1):
    return await env.ctx.items.by_source(CHAT, msg_id)


async def test_edit_updates_closes_and_adds_without_duplicates(both):
    env = both
    lab, dz, rega = await env.ctx.intake.handle_message(make_msg("лаба 3 вычгем\nдз стата\nкупить скотч"))
    await env.ctx.actions.accept(lab.id)
    await env.ctx.actions.accept(dz.id)
    cards_before = len(env.tg.cards())

    env.llm.rules = {"до пт": {"type": "deadline", "date": "2026-10-23"}}
    edited = make_msg("лаба 3 вычгем до пт\nкупить скотч\nсозвон в чт", edited=datetime(2026, 10, 16, 14, tzinfo=MSK))
    await env.ctx.intake.handle_edit(edited)

    items = {i.id: i for i in await _items(env)}
    assert len(items) == 4  # three old ones updated in place, one new
    assert items[lab.id].title == "лаба 3 вычгем до пт" and items[lab.id].type == ItemType.DEADLINE
    assert items[lab.id].start_at.date() == date(2026, 10, 23)
    assert items[dz.id].status == ItemStatus.DONE  # deleted line closes the item
    assert items[rega.id].status == env.new_status
    new = [i for i in items.values() if i.id not in (lab.id, dz.id, rega.id)]
    assert [i.title for i in new] == ["созвон в чт"] and new[0].status == env.new_status
    assert len(env.tg.cards()) == (cards_before + 1 if env.cards_mode else 0)
    # the calendar event of the lab moved to the deadline day (same event, not a second one)
    assert len(env.cal.events) == 1 and "DTSTART;VALUE=DATE:20261023" in env.cal.events[items[lab.id].calendar_uid]

    # editing again with the same text changes nothing
    await env.ctx.intake.handle_edit(edited)
    assert len(await _items(env)) == 4

    # /undo reverts the whole edit
    await env.ctx.actions.undo()
    items = {i.id: i for i in await _items(env)}
    assert items[dz.id].status == ItemStatus.ACTIVE
    assert items[lab.id].title == "лаба 3 вычгем" and items[lab.id].start_at is None
    assert next(i for i in items.values() if i.title == "созвон в чт").status == ItemStatus.DROPPED
    assert env.cal.events == {}  # lab lost its date again, so no event


async def test_strikethrough_in_edit_closes_item(both):
    env = both
    first, second = await env.ctx.intake.handle_message(make_msg("лаба\nдз"))
    await env.ctx.actions.accept(second.id)
    await env.ctx.intake.handle_edit(make_msg("лаба\nдз", edited=datetime(2026, 10, 16, 15, 10, tzinfo=MSK),
                                              struck=[(5, 7)]))
    assert (await env.ctx.items.get(second.id)).status == ItemStatus.DONE
    assert (await env.ctx.items.get(first.id)).status == env.new_status


async def test_weekly_plan_days_come_from_message_date(env):
    env.clock.set(datetime(2026, 10, 18, 20, 0, tzinfo=MSK))  # Sunday -> plan for next week
    env.llm.rules = {"лаба": {"date": "2026-10-12"}}  # the model is wrong; code fixes the day
    items = await env.ctx.intake.handle_message(make_msg(
        "ВТОРНИК (тренировка)\nлаба\nСРЕДА\nдз", date=datetime(2026, 10, 18, 20, 0, tzinfo=MSK)))
    days = {i.title: i.start_at.date() for i in items}
    assert days == {"тренировка": date(2026, 10, 20), "лаба": date(2026, 10, 20), "дз": date(2026, 10, 21)}


async def test_editing_a_sunday_plan_on_saturday_keeps_its_week(env):
    sunday = datetime(2026, 10, 18, 20, 0, tzinfo=MSK)
    env.clock.set(sunday)
    await env.ctx.intake.handle_message(make_msg("ПОНЕДЕЛЬНИК\nлаба", date=sunday))
    saturday = datetime(2026, 10, 24, 10, 0, tzinfo=MSK)
    env.clock.set(saturday)
    await env.ctx.intake.handle_edit(make_msg("ПОНЕДЕЛЬНИК\nлаба 2", date=sunday, edited=saturday))
    (item,) = await _items(env)
    assert item.title == "лаба 2" and item.start_at.date() == date(2026, 10, 19)


async def test_llm_error_falls_back_to_plain_cards(both):
    env = both
    env.llm.fail = LLMError("down")
    items = await env.ctx.intake.handle_message(make_msg("лаба / дз"))
    assert [i.title for i in items] == ["лаба", "дз"] and {i.status for i in items} == {env.new_status}
    if env.cards_mode:
        assert "не уверен" in env.tg.cards()[0].text
    else:
        assert env.tg.cards() == [] and env.tg.reactions == [(1, "🤔")]


async def test_budget_exhausted_notice_once_per_day(both):
    env = both
    env.llm.fail = BudgetExceeded("limit")
    await env.ctx.intake.handle_message(make_msg("лаба"))
    await env.ctx.intake.handle_message(make_msg("дз", msg_id=2))
    notices = [s for s in env.tg.sent if "только календарь" in s.text]
    assert len(notices) == 1 and notices[0].thread_id == 10
    assert len(env.tg.cards()) == (2 if env.cards_mode else 0)
    assert len(env.tg.reactions) == (0 if env.cards_mode else 2)


async def test_docs_topic_never_reaches_llm(both):
    env = both
    items = await env.ctx.intake.handle_message(make_msg("паспорт 1234 567890", thread_id=30, topic="docs"))
    assert items == [] and env.llm.calls == []


async def test_glossary_message_in_itmo(env):
    await env.ctx.intake.handle_message(make_msg("матан = математический анализ\nтервер = теория вероятностей",
                                                 thread_id=20, topic="itmo"))
    glossary = await env.ctx.glossary.all()
    assert glossary["матан"] == "математический анализ" and "вычгем" in glossary
    assert env.tg.cards() == [] and env.llm.calls == []
    # the next parse request carries the glossary
    await env.ctx.intake.handle_message(make_msg("матан дз", msg_id=2, thread_id=20, topic="itmo"))
    assert "тервер = теория вероятностей" in env.llm.calls[-1][2]


async def test_study_stages_advance_on_done(env):
    env.llm.rules = {"лаба": {"stage": "do", "subject": "вычислительная геометрия"}}
    (item,) = await env.ctx.intake.handle_message(make_msg("лаба 2 вычгем", thread_id=20, topic="itmo"))
    await env.ctx.actions.accept(item.id)
    assert (await env.ctx.actions.done(item.id)).stage == "defend"
    assert (await env.ctx.actions.done(item.id)).stage == "upload"
    final = await env.ctx.actions.done(item.id)
    assert final.status == ItemStatus.DONE
    kinds = [r["kind"] for r in await env.ctx.plan_events.since(env.clock.now() - timedelta(days=1))]
    assert kinds == ["stage_changed", "stage_changed", "day_closed"]


# --- notifier -------------------------------------------------------------------

async def test_notifier_daily_limit(env):
    sent = [await env.ctx.notifier.send("t", f"msg {n}") for n in range(8)]
    assert sum(1 for s in sent if s) == 6


async def test_notifier_quiet_hours_defer_and_flush(env):
    env.clock.set(datetime(2026, 10, 16, 23, 45, tzinfo=MSK))
    assert await env.ctx.notifier.send("t", "ночью") is None
    assert env.tg.sent == []
    env.clock.set(datetime(2026, 10, 17, 8, 5, tzinfo=MSK))
    assert await env.ctx.notifier.flush_outbox() == 1
    assert env.tg.sent[0].text == "ночью" and env.tg.sent[0].thread_id == 10


async def test_notifier_mute(env):
    await env.ctx.mutes.mute("gym", env.clock.now() + timedelta(hours=2))
    assert await env.ctx.notifier.send("t", "тренировка", topic="gym", mute_topic="gym") is None
    env.clock.set(env.clock.now() + timedelta(hours=3))
    assert await env.ctx.notifier.send("t", "тренировка", topic="gym", mute_topic="gym") is not None


async def test_notifier_photo_follows_mute_quiet_hours_and_limit(env):
    await env.ctx.topics.upsert(90, "бот")
    notifier = env.ctx.notifier
    env.clock.set(datetime(2026, 10, 16, 23, 45, tzinfo=MSK))
    assert await notifier.send_photo("monthly", b"png", "ночью", topic="bot") is None
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM outbox") == 0  # a picture is dropped, not deferred
    env.clock.set(datetime(2026, 10, 17, 12, 0, tzinfo=MSK))
    await env.ctx.mutes.mute("summary", env.clock.now() + timedelta(hours=1))
    assert await notifier.send_photo("monthly", b"png", "тихо", topic="bot", mute_topic="summary") is None
    msg_id = await notifier.send_photo("monthly", b"png", "днём", topic="bot")
    assert msg_id and env.tg.messages[msg_id].thread_id == 90 and env.tg.photos == [b"png"]
    for n in range(5):
        await notifier.send("t", f"msg {n}")
    assert await notifier.send_photo("monthly", b"png", "сверх лимита", topic="bot") is None
    rows = await env.ctx.db.fetchall("SELECT kind, sent, reason FROM proactive_log WHERE kind = 'monthly'")
    assert [tuple(r) for r in rows] == [("monthly", 0, "quiet_hours"), ("monthly", 0, "muted"), ("monthly", 1, None),
                                        ("monthly", 0, "daily_limit")]


WEEK_PLAN = """12 ноября концерт
19 ноября - банк, выписка

ПОНЕДЕЛЬНИК
справка - занести

ВТОРНИК (тренировка)

СРЕДА

ЧЕТВЕРГ
стату деф

ПЯТНИЦА
ССЫЛКИ НЕДЕЛИ

СУББОТА (тренировка)

ВОСКРЕСЕНЬЕ"""


async def test_a_weekly_plan_from_summary(env):
    """A pinned weekly plan (written on a Thursday): day lines map onto that week."""
    written = datetime(2026, 9, 24, 15, 0, tzinfo=MSK)
    env.clock.set(written)
    env.llm.rules = {
        "концерт": {"type": "event", "date": "2026-11-12"},
        "банк": {"type": "event", "date": "2026-11-19"},
        "ССЫЛКИ НЕДЕЛИ": None,  # a link-heading, not an item
        "стату деф": {"type": "task", "subject": "статистика", "stage": "defend"},
    }
    items = await env.ctx.intake.handle_message(make_msg(WEEK_PLAN, date=written))
    by_title = {i.title: i.start_at.date() for i in items}
    assert by_title["12 ноября концерт"] == date(2026, 11, 12)
    assert by_title["19 ноября - банк, выписка"] == date(2026, 11, 19)
    assert by_title["справка - занести"] == date(2026, 9, 21)
    assert by_title["стату деф"] == date(2026, 9, 24)
    trainings = sorted(i.start_at.date() for i in items if i.title == "тренировка")
    assert trainings == [date(2026, 9, 22), date(2026, 9, 26)]
    assert "ССЫЛКИ НЕДЕЛИ" not in by_title and len(items) == 6


async def test_ignored_topics_are_left_alone(env):
    await env.ctx.topics.upsert(90, "eng")
    items = await env.ctx.intake.handle_message(make_msg("выучить 20 слов", thread_id=90, topic="eng"))
    assert items == [] and env.llm.calls == []


async def test_title_keeps_the_owners_words(env):
    """Titles may drop dates, never rephrase («стату деф» is not «статус защитить»)."""
    env.llm.rules = {"стату": {"title": "статус защитить", "type": "deadline"}}
    (item,) = await env.ctx.intake.handle_message(make_msg("стату деф"))
    assert item.title == "стату деф"
    env.llm.rules = {"лаба": {"title": "лаба 3 вычгем", "type": "deadline", "date": "2026-10-23"}}
    (item,) = await env.ctx.intake.handle_message(make_msg("лаба 3 вычгем до пт", msg_id=2))
    assert item.title == "лаба 3 вычгем"  # dropping the date words is fine


async def test_blank_line_ends_the_day_block(env):
    env.clock.set(datetime(2026, 10, 25, 15, 0, tzinfo=MSK))  # Sunday: the plan is for next week
    items = await env.ctx.intake.handle_message(make_msg(
        "СУББОТА\nкупить воду\n\nВОСКРЕСЕНЬЕ\n\nполить цветы\nразобрать полку",
        date=datetime(2026, 10, 25, 15, 0, tzinfo=MSK)))
    by_title = {i.title: i.start_at for i in items}
    assert by_title["купить воду"].date() == date(2026, 10, 31)
    assert by_title["полить цветы"] is None and by_title["разобрать полку"] is None


async def test_trainings_default_to_seven_pm(env):
    env.clock.set(datetime(2026, 10, 25, 15, 0, tzinfo=MSK))
    items = await env.ctx.intake.handle_message(make_msg(
        "ВТОРНИК (тренировка)\nсправка - занести", date=datetime(2026, 10, 25, 15, 0, tzinfo=MSK)))
    training = next(i for i in items if i.title == "тренировка")
    assert (training.start_at.hour, training.start_at.minute, training.all_day) == (19, 0, False)
    assert training.end_at - training.start_at == timedelta(minutes=90) and training.topic == "gym"
    assert next(i for i in items if i.title != "тренировка").all_day  # other lines are untouched
    await env.ctx.kv.set("training_time", "18:30")
    (later,) = await env.ctx.intake.handle_message(make_msg("ЧЕТВЕРГ (тренировка)", msg_id=5,
                                                            date=datetime(2026, 10, 25, 15, 0, tzinfo=MSK)))
    assert later.start_at.hour == 18 and later.start_at.minute == 30


# --- /undo is about the owner's last action ---------------------------------------------------------------

async def test_undo_skips_background_jobs(env):
    from planner.models import Item, ItemStatus, ItemType

    (lab,) = await env.ctx.actions.propose([Item(type=ItemType.TASK, title="лаба", topic="itmo")])
    await env.ctx.actions.accept(lab.id)
    await env.ctx.actions.done(lab.id)
    async with env.ctx.actions.group("myitmo", actor="bot", background=True) as g:  # a sync after it
        await g.save(None, Item(type=ItemType.EVENT, title="пара", status=ItemStatus.ACTIVE, topic="itmo"))
    restored = await env.ctx.actions.undo()
    assert [i.title for i in restored] == ["лаба"] and restored[0].status == ItemStatus.ACTIVE


async def test_a_consequence_is_undone_with_the_action(env):
    from planner.models import Item, ItemStatus, ItemType

    async def follow(event):  # like the birthday conversion or the reopened training series
        if event.kind == "accept":
            await env.ctx.actions.update(event.item.id, actor="bot", action="x", group_id=event.group_id,
                                         title=event.item.title + " (ежегодно)")

    env.ctx.bus.subscribe(follow)
    (bday,) = await env.ctx.actions.propose([Item(type=ItemType.EVENT, title="др Коли", topic="fam")])
    await env.ctx.actions.accept(bday.id)
    assert (await env.ctx.items.get(bday.id)).title == "др Коли (ежегодно)"
    await env.ctx.actions.undo()
    item = await env.ctx.items.get(bday.id)
    assert item.title == "др Коли" and item.status == ItemStatus.PROPOSED  # both steps undone


async def test_a_failing_job_says_so_once_a_day_and_when_it_recovers(env):
    from planner.features.base import JobSpec
    from planner.scheduler import Scheduler

    await env.ctx.topics.upsert(90, "бот")
    state = {"fail": True}

    async def job(ctx):
        if state["fail"]:
            raise ValueError("boom")

    run = Scheduler(env.ctx)._runner(JobSpec("t.job", job, interval_seconds=60))
    await run()
    await run()
    assert [s.text for s in env.tg.sent] == ["⚠️ задача t.job упала: ValueError"]
    state["fail"] = False
    await run()
    assert env.tg.sent[-1].text == "✅ задача t.job снова работает"


# --- parser and intake ------------------------------------------------------------------------------

def _parse_contents(env):
    return [c for task, _, c in env.llm.calls if task == "parse"]


async def test_headings_are_context_but_never_a_paid_call(env):
    # a heading alone is not sent to the model; with lines it is shown but not asked for
    assert await env.ctx.intake.handle_message(make_msg("РАЗОВЫЕ ДЕЛА:")) == []
    assert env.llm.calls == []
    await env.ctx.intake.handle_message(make_msg("РАЗОВЫЕ ДЕЛА:\nлаба", msg_id=2))
    (content,) = _parse_contents(env)
    assert "[0] РАЗОВЫЕ ДЕЛА: [заголовок]" in content and content.endswith("Разбери сегменты: 1")


@pytest.mark.parametrize(("text", "when"), [
    ("дойти до сути вещей", False), ("до", False), ("идея: бот для зала", False),
    ("курсач до 20", True), ("эссе до конца недели", True), ("до пт", True), ("созвон в 19:00", True),
])
def test_a_bare_do_in_a_note_is_not_a_date(text, when):
    """«до» alone must not pull ideas into the paid parse. A note goes to the model only when it names a when."""
    from planner.services.parse import mentions_when

    assert mentions_when(text) is when


async def test_lines_kept_as_is_are_parsed_again_on_an_edit_the_next_day(env):
    # lines saved without the LLM are parsed again, not left undated forever
    env.llm.fail = BudgetExceeded("limit")
    (lab,) = await env.ctx.intake.handle_message(make_msg("лаба в пт"))
    assert lab.meta["fallback"] == "2026-10-16" and lab.start_at is None
    notice = next(s for s in env.tg.sent if "только календарь" in s.text)
    assert "кнопками" not in notice.text

    env.llm.fail = None
    env.llm.rules = {"лаба": {"date": "2026-10-23"}}
    await env.ctx.intake.handle_edit(make_msg("лаба в пт\nдз", edited=datetime(2026, 10, 16, 13, 0, tzinfo=MSK)))
    assert _parse_contents(env)[-1].endswith("Разбери сегменты: 1")  # the same day: not retried yet

    env.clock.set(datetime(2026, 10, 17, 10, 0, tzinfo=MSK))
    await env.ctx.intake.handle_edit(make_msg("лаба в пт\nдз\nвода",
                                              edited=datetime(2026, 10, 17, 10, 0, tzinfo=MSK)))
    assert _parse_contents(env)[-1].endswith("Разбери сегменты: 0, 2")
    lab = await env.ctx.items.get(lab.id)
    assert lab.start_at.date() == date(2026, 10, 23) and "fallback" not in lab.meta
    calls = len(env.llm.calls)
    await env.ctx.intake.handle_edit(make_msg("лаба в пт\nдз\nвода",
                                              edited=datetime(2026, 10, 17, 10, 5, tzinfo=MSK)))
    assert len(env.llm.calls) == calls  # nothing left to retry, nothing changed


async def test_malformed_model_output_keeps_the_lines(env):
    # without a catch-all, odd shapes are handled where they are read
    env.llm.responses["parse"] = lambda content: {
        "items": ["лаба", {"segment": [0]}, {**default_parse_item(1, "дз"), "stage": ["do"]}], "skipped": 3,
    }
    items = await env.ctx.intake.handle_message(make_msg("лаба\nдз"))
    assert sorted(i.title for i in items) == ["дз", "лаба"]
    assert next(i for i in items if i.title == "дз").stage is None


async def test_parser_bugs_are_not_swallowed(env, monkeypatch):
    # a bug of ours must not become a silent «не уверен» card
    def broken(*args, **kwargs):
        raise RuntimeError("our bug")

    monkeypatch.setattr(env.ctx.parser, "to_drafts", broken)
    with pytest.raises(RuntimeError):
        await env.ctx.intake.handle_message(make_msg("лаба"))


async def test_training_time_is_fresh_for_drafts_built_without_parse(env):
    # vision calls to_drafts directly: it must not get the value of the last parse()
    from planner.text.segment import segment_message

    await env.ctx.kv.set("training_time", "18:30")
    msg = make_msg("тренировка")
    raw = {**default_parse_item(0, "тренировка"), "date": "2026-10-19"}
    (draft,) = env.ctx.parser.to_drafts({"items": [raw]}, msg, segment_message(msg.text, []))
    assert (draft.item.start_at.hour, draft.item.start_at.minute) == (18, 30)


async def test_the_llm_facade_redacts_before_the_provider_sees_it(env):
    await env.ctx.intake.handle_message(make_msg("оплатить 4111 1111 1111 1111 до пт"))
    ((task, data_class, asked),) = env.llm.calls
    assert (task, data_class) == ("parse", "text") and "4111 1111 1111 1111" in asked
    assert "4111" not in env.llm.requests[-1].content


@pytest.mark.parametrize("hidden", ["docs", "reminds", "yt", "bot", "feed", "private"])
async def test_a_summary_line_never_goes_to_a_hidden_topic(env, hidden):
    """The model files a plan line under docs: a line of the owner's plan must stay where he sees it."""
    env.llm.rules = {"банк": {"title": "банк, выписка", "type": "event", "date": "2026-11-20", "start_time": "12:00",
                             "topic_guess": hidden},
                     "концерт": {"title": "концерт", "type": "event", "date": "2026-11-12", "topic_guess": "gym"}}
    await env.ctx.intake.handle_message(make_msg("12 ноября концерт\n20 ноября 12:00 - банк, выписка"))
    assert {i.title: i.topic for i in await _items(env)} == {"концерт": "gym", "банк, выписка": "summary"}


async def test_items_already_filed_under_a_hidden_topic_come_back_to_their_message(env):
    from planner.migrations import CORE_MIGRATIONS, migrate

    await env.ctx.intake.handle_message(make_msg("20 ноября 12:00 - банк, выписка\nкупить хлеб", msg_id=962))
    hidden, kept = await _items(env, 962)
    await env.ctx.db.execute("UPDATE items SET topic = 'docs' WHERE id = ?", (hidden.id,))  # what the parser did
    await env.ctx.db.execute("DELETE FROM schema_migrations WHERE owner = 'core' AND name = '0007_plan_topics'")
    assert await migrate(env.ctx.db, "core", CORE_MIGRATIONS) == ["0007_plan_topics"]
    assert [(await env.ctx.items.get(i.id)).topic for i in (hidden, kept)] == ["summary", "summary"]
