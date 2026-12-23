"""Regressions of the core (each test names the failure it guards against)."""

import asyncio
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from planner.bot.handlers_cards import card_action
from planner.config import Settings
from planner.llm.base import LLMError
from planner.llm.guard import AggregateViolation, assert_aggregate_only
from planner.models import ItemStatus
from planner.settings import validate_setting
from planner.text.dates import has_explicit_date, roll_forward_if_past
from planner.text.diff import diff_segments
from planner.text.segment import segment_message
from tests.fakes import CHAT, make_env, make_msg

MSK = ZoneInfo("Europe/Moscow")


@pytest.fixture
async def env(db, clock):
    return await make_env(db, clock)


def test_blank_ids_in_env_mean_setup_mode(monkeypatch):
    monkeypatch.setenv("OWNER_ID", "")
    monkeypatch.setenv("PLANNER_CHAT_ID", "")
    settings = Settings(_env_file=None)
    assert settings.setup_mode and settings.planner_chat_id is None


async def test_concurrent_edits_do_not_duplicate_new_lines(env):
    await env.ctx.intake.handle_message(make_msg("лаба"))
    edit = make_msg("лаба\nдз", edited=datetime(2026, 10, 16, 12, 1, tzinfo=MSK))
    await asyncio.gather(env.ctx.intake.handle_edit(edit), env.ctx.intake.handle_edit(edit))
    assert sorted(i.title for i in await env.ctx.items.by_source(CHAT, 1)) == ["дз", "лаба"]


async def test_typo_fix_keeps_a_date_set_with_the_button(env):
    (item,) = await env.ctx.intake.handle_message(make_msg("позвонить в деканта"))
    await env.ctx.actions.set_date(item.id, date(2026, 10, 20))
    await env.ctx.intake.handle_edit(make_msg("позвонить в деканат", edited=datetime(2026, 10, 16, 13, 0, tzinfo=MSK)))
    item = await env.ctx.items.get(item.id)
    assert item.title == "позвонить в деканат" and item.start_at.date() == date(2026, 10, 20)


async def test_llm_outage_during_edit_keeps_the_event(both):
    env = both
    env.llm.rules = {"созвон": {"type": "event", "date": "2026-10-21", "start_time": "15:00"}}
    (item,) = await env.ctx.intake.handle_message(make_msg("созвон 15:00"))
    await env.ctx.actions.accept(item.id)
    env.llm.fail = LLMError("down")
    await env.ctx.intake.handle_edit(make_msg("созвон 15:00 (зум)", edited=datetime(2026, 10, 16, 13, 0, tzinfo=MSK)))
    item = await env.ctx.items.get(item.id)
    assert item.start_at.hour == 15 and item.calendar_uid in env.cal.events


async def test_model_dropping_a_line_still_gives_a_card(both):
    env = both
    env.llm.responses["parse"] = lambda content: {"items": [], "skipped": []}
    items = await env.ctx.intake.handle_message(make_msg("лаба / дз"))
    assert [i.title for i in items] == ["лаба", "дз"] and {i.status for i in items} == {env.new_status}
    assert len(env.tg.cards()) == (2 if env.cards_mode else 0)


async def test_malformed_llm_output_falls_back(env):
    env.llm.responses["parse"] = lambda content: {"items": "oops"}
    items = await env.ctx.intake.handle_message(make_msg("лаба"))
    assert [i.title for i in items] == ["лаба"]


async def test_docs_text_is_not_stored(env):
    await env.ctx.intake.handle_message(make_msg("ИНН 7700000000", thread_id=30, topic="docs"))
    assert await env.ctx.messages.get(CHAT, 1) is None and env.llm.calls == []


async def test_double_tap_on_stage_button_advances_once(env):
    env.llm.rules = {"лаба": {"stage": "do"}}
    (item,) = await env.ctx.intake.handle_message(make_msg("лаба 2", thread_id=20, topic="itmo"))
    await env.ctx.actions.accept(item.id)
    for _ in range(2):  # both taps carry the stage the card showed
        await card_action(env.ctx, "done", item.id, chat_id=CHAT, thread_id=20, card_msg_id=1, extra="do")
    assert (await env.ctx.items.get(item.id)).stage == "defend"


async def test_postpone_never_leaves_an_item_in_the_past(env):
    (item,) = await env.ctx.intake.handle_message(make_msg("дело"))
    await env.ctx.actions.set_date(item.id, date(2026, 10, 10))
    moved = await env.ctx.actions.postpone(item.id, 1)
    assert moved.start_at.date() == env.clock.today()


async def test_undo_on_one_card_reverts_only_that_item(env):
    a, b = await env.ctx.intake.handle_message(make_msg("лаба\nдз"))
    await env.ctx.actions.accept(a.id)
    await env.ctx.actions.accept(b.id)
    await env.ctx.intake.handle_edit(make_msg("лаба 2\nдз 2", edited=datetime(2026, 10, 16, 13, 0, tzinfo=MSK)))
    await env.ctx.actions.undo(item_id=a.id)
    assert (await env.ctx.items.get(a.id)).title == "лаба"
    assert (await env.ctx.items.get(b.id)).title == "дз 2"


async def test_lines_removed_in_an_edit_do_not_count_as_rejected(both):
    env = both
    (item,) = await env.ctx.intake.handle_message(make_msg("лаба"))
    await env.ctx.intake.handle_edit(make_msg("", edited=datetime(2026, 10, 16, 13, 0, tzinfo=MSK)))
    # a draft nobody accepted just goes; his own tracked line deleted from the plan is done
    gone = ItemStatus.DROPPED if env.cards_mode else ItemStatus.DONE
    assert (await env.ctx.items.get(item.id)).status == gone
    assert all(c.state != "rejected" for c in await env.ctx.cards_repo.for_item(item.id))


async def test_outbox_keeps_messages_over_the_daily_limit(env):
    env.clock.set(datetime(2026, 10, 16, 23, 45, tzinfo=MSK))
    await env.ctx.notifier.send("t", "ночью")
    env.clock.set(datetime(2026, 10, 17, 9, 0, tzinfo=MSK))
    for n in range(6):
        await env.ctx.notifier.send("t", f"днём {n}")
    assert await env.ctx.notifier.flush_outbox() == 0
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM outbox") == 1
    env.clock.set(datetime(2026, 10, 18, 9, 0, tzinfo=MSK))
    assert await env.ctx.notifier.flush_outbox() == 1


async def test_outbox_over_the_daily_limit_still_sends_the_morning_queued_after(env):
    env.clock.set(datetime(2026, 10, 16, 23, 45, tzinfo=MSK))
    await env.ctx.notifier.send("t", "ночью")
    await env.ctx.notifier.send("morning", "утро")  # the morning time set inside the quiet hours
    env.clock.set(datetime(2026, 10, 17, 9, 0, tzinfo=MSK))
    for n in range(6):
        await env.ctx.notifier.send("t", f"днём {n}")
    assert await env.ctx.notifier.flush_outbox() == 1
    assert env.tg.sent[-1].text == "утро"
    assert [r["kind"] for r in await env.ctx.db.fetchall("SELECT kind FROM outbox")] == ["t"]


async def test_card_tap_after_the_card_message_is_gone(env):
    (item,) = await env.ctx.intake.handle_message(make_msg("дело"))
    env.tg.messages.clear()  # every edit now raises KeyError (a LookupError), like a deleted message
    await env.ctx.actions.accept(item.id)
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.ACTIVE


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("morning_time", "09:15", "09:15"),
        ("weekly_time", "Sun 18:00", "sun 18:00"),
        ("quiet_hours", "23:00-07:30", "23:00-07:30"),
        ("push_limit", "4", 4),
        ("ask_mood", "да", True),
        ("itmo_day", "чт", "thu"),
        ("gym_days", "вт,чт", ["tue", "thu"]),
        ("deadline_offsets", "1,7,3", [7, 3, 1]),
    ],
)
def test_settings_are_normalized(key, value, expected):
    assert validate_setting(key, value) == expected


@pytest.mark.parametrize(
    ("key", "value"),
    [("morning_time", "8.30"), ("quiet_hours", "off"), ("push_limit", "abc"), ("itmo_day", "someday"),
     ("nope", 1)],
)
def test_bad_settings_are_rejected(key, value):
    with pytest.raises(ValueError):
        validate_setting(key, value)


@pytest.mark.parametrize("payload", [{"x": "4276123456789010"}, {"n": 79161234567}, ["12345678"]])
def test_guard_rejects_long_digit_strings_and_huge_numbers(payload):
    with pytest.raises(AggregateViolation):
        assert_aggregate_only(payload)


def test_explicit_date_detection():
    assert has_explicit_date("сдать до 9.11") and has_explicit_date("кр 5 марта")
    assert not has_explicit_date("лаба 3 вычгем") and not has_explicit_date("2 пары")
    assert not has_explicit_date("в 15.30") and not has_explicit_date("1 маршрутка")


def test_day_month_is_not_mistaken_for_a_year():
    assert roll_forward_if_past(date(2026, 11, 9), date(2026, 12, 3), "сдать 9.11") == date(2027, 11, 9)


def test_new_lab_number_is_a_new_item_but_a_new_time_is_a_change():
    d = diff_segments(segment_message("лаба 3 вычгем"), segment_message("лаба 4 вычгем"))
    assert len(d.removed) == 1 and len(d.added) == 1
    d = diff_segments(segment_message("созвон 15:00"), segment_message("созвон 16:00"))
    assert len(d.changed) == 1


async def test_task_spawned_inside_a_transaction_waits_for_it(db):
    await db.execute("CREATE TABLE t (x INTEGER)")
    async with db.transaction():
        task = asyncio.create_task(db.execute("INSERT INTO t VALUES (2)"))
        await asyncio.sleep(0.01)
        assert not task.done()  # it does not slip into our transaction
        await db.execute("INSERT INTO t VALUES (1)")
    await task
    assert await db.fetchval("SELECT COUNT(*) FROM t") == 2


async def test_rollback_does_not_lose_a_concurrent_tasks_write(db):
    await db.execute("CREATE TABLE t (x INTEGER)")
    task = None
    with pytest.raises(RuntimeError):
        async with db.transaction():
            task = asyncio.create_task(db.execute("INSERT INTO t VALUES (2)"))
            await db.execute("INSERT INTO t VALUES (1)")
            raise RuntimeError("boom")
    await task
    assert await db.fetchval("SELECT x FROM t") == 2



def test_the_owner_accessor_reads_the_two_ids_in_one_place():
    owner = Settings(_env_file=None, owner_id=111, planner_chat_id=-100).owner
    assert (owner.id, owner.chat_id, owner.dm_chat, owner.chats) == (111, -100, 111, (-100, 111))
    assert owner.is_owner(111) and not owner.is_owner(222) and not owner.is_owner(None)
    assert owner.in_planner(-100) and not owner.in_planner(111)
    assert owner.owns_chat(111) and owner.owns_chat(-100) and not owner.owns_chat(-5) and not owner.owns_chat(None)
    unset = Settings(_env_file=None).owner
    assert unset.chats == () and not unset.is_owner(None) and not unset.in_planner(None)


async def test_undo_of_a_line_edit_then_striking_the_line_closes_the_item(db, clock):
    """/undo of a line edit must restore the line hash on the item as well as on the segment."""
    e = await make_env(db, clock)
    (item,) = await e.ctx.intake.handle_message(make_msg("лаба стата"))
    await e.ctx.intake.handle_edit(make_msg("лаба стата 3", edited=datetime(2026, 10, 16, 13, 0, tzinfo=MSK)))
    await e.ctx.actions.undo()  # /undo: the title edit taken back
    text = "лаба стата 3"
    await e.ctx.intake.handle_edit(make_msg(text, edited=datetime(2026, 10, 16, 14, 0, tzinfo=MSK),
                                            struck=[(0, len(text))]))
    assert (await e.ctx.items.get(item.id)).status == ItemStatus.DONE



@pytest.mark.parametrize(("text", "hh"), [("созвон в 7 вечера", 19), ("встреча в 3 дня", 15), ("обед в полдень", 12),
                                          ("созвон сейчас", 11)])
async def test_a_spoken_time_equal_to_the_send_minute_is_kept(db, clock, text, hh):
    from tests.fakes import default_parse_item

    e = await make_env(db, clock)
    msg = make_msg(text, topic="summary", date=datetime(2026, 10, 16, hh, 0, 30, tzinfo=MSK))
    segs = segment_message(text, [])
    data = {"items": [{**default_parse_item(s.idx, s.text), "type": "event", "date": "2026-10-16",
                       "start_time": f"{hh:02d}:00"} for s in segs], "skipped": []}
    (d,) = e.ctx.parser.to_drafts(data, msg, segs)
    assert d.item.start_at is not None and d.item.start_at.hour == hh and not d.item.all_day


async def test_the_send_minute_alone_is_still_dropped(db, clock):
    from tests.fakes import default_parse_item

    e = await make_env(db, clock)
    text = "созвон с Колей сегодня"
    msg = make_msg(text, topic="summary", date=datetime(2026, 10, 16, 19, 0, 30, tzinfo=MSK))
    segs = segment_message(text, [])
    data = {"items": [{**default_parse_item(s.idx, s.text), "type": "event", "date": "2026-10-16",
                       "start_time": "19:00"} for s in segs], "skipped": []}
    (d,) = e.ctx.parser.to_drafts(data, msg, segs)
    assert d.item.all_day


async def test_a_note_with_a_day_the_model_skipped_is_kept_as_a_note(db, clock):
    from planner.models import ItemType

    e = await make_env(db, clock)
    text = "в пт созвон с Колей про идею бота"
    e.llm.rules["созвон"] = None  # the model put it in skipped
    msg = make_msg(text, thread_id=95, topic="it")
    segs = segment_message(text, [], whole=True)
    result = await e.ctx.parser.parse(msg, segs, segs)
    assert [d.item.type for d in result.drafts] == [ItemType.NOTE]


async def test_a_double_tap_on_postpone_moves_one_day(db, clock):
    from planner.services.cards import card_version

    e = await make_env(db, clock)
    e.llm.rules["лаба стата"] = {"type": "deadline", "date": "2026-10-20"}
    (item,) = await e.ctx.intake.handle_message(make_msg("лаба стата 20.10"))
    stamp = card_version(item)
    for _ in range(2):
        await card_action(e.ctx, "post", item.id, chat_id=CHAT, thread_id=10, card_msg_id=500, extra=stamp)
    assert (await e.ctx.items.get(item.id)).start_at.date() == date(2026, 10, 21)
