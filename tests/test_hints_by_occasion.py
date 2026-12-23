"""Hints by occasion: a sign-up sheet link
under the owner's receipt with «Следить», a timed item without a reminder, a timetable typed by hand (a guest), and
a question about rates with the markets off (a guest). Each once in a life, within the engine's limit."""

from datetime import UTC, datetime, timedelta

import pytest
from aiogram.types import CallbackQuery, Message, Update, User

from planner.features import load_features
from planner.features.media import SCHEDULE_HINT, MediaFeature
from planner.models import Item, ItemType
from planner.services import hints
from tests.fakes import OWNER, live_env, make_env, wired
from tests.test_access import UID, buttons, make_access, press, say, started, stopped, texts
from tests.test_access import let_in as admit
from tests.test_capture import BOT, DZ, FORUM, says
from tests.test_runs_instance import tenant_of
from tests.tg_session import RecordingSession

SHEET = "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/edit#gid=0"
TIMETABLE = "пн 10:00 матан\nвт 12:00 физика\nср 9:30 английский"
SCHEDULE_KEY = "state:hint:media.schedule"


@pytest.fixture
async def owner(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path), features=[*load_features(("signup",))])
    await e.ctx.topics.upsert(BOT, "бот")
    e.llm.rules = dict(DZ)
    async with wired(e):
        await e.bot.session.close()
        e.bot.session = RecordingSession()  # a button's answer goes nowhere; the receipt's edits are e.tg's
        yield e


async def past_first_day(main, tmp_path, features=None):
    t = await tenant_of(main, tmp_path, features=features)
    t.discover[:] = [d for d in t.discover if not d.first_day]  # his first day is behind him
    return t


@pytest.fixture
async def guest(db, clock, tmp_path):
    t = await past_first_day((await make_env(db, clock, data_dir=str(tmp_path))).ctx, tmp_path)
    yield t
    await t.db.close()


@pytest.fixture
async def student(db, clock, tmp_path):
    main = (await make_env(db, clock, data_dir=str(tmp_path))).ctx
    t = await past_first_day(main, tmp_path, features=[MediaFeature()])
    yield t
    await t.db.close()


async def tap(env, sent, data):
    """A button under the receipt `sent`, pressed by the owner through the dispatcher."""
    env.n += 1
    shown = Message(message_id=sent.msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=FORUM,
                    from_user=User(id=1, is_bot=True, first_name="bot"), text="📌", reply_markup=sent.kb,
                    message_thread_id=BOT, is_topic_message=True)
    query = CallbackQuery(id=str(env.n), from_user=User(id=OWNER, is_bot=False, first_name="P"), chat_instance="c",
                          message=shown, data=data)
    await env.dp.feed_update(env.bot, Update(update_id=env.n, callback_query=query))


def ending(datas: list[str], tail: str) -> str:
    return next(b for b in datas if b.endswith(tail))


# --- №1: a sign-up sheet (the owner's; a guest has no /watch) ---


# --- №2: a reminder (the core's, everybody's) ---

def timed(clock, days: int, *, all_day: bool = False) -> Item:
    start = (clock.now() + timedelta(days=days)).replace(hour=18, minute=0, second=0, microsecond=0)
    return Item(ItemType.EVENT, "созвон", start_at=start, all_day=all_day)


async def remind_line(ctx, *items: Item) -> str:
    return await hints.offer(ctx, "receipt", hints.Occasion("созвон в 18:00", items=items))


async def test_a_timed_item_today_or_tomorrow_gets_the_reminder_line(guest, clock):
    assert await remind_line(guest, timed(clock, 1)) == hints.REMIND_HINT
    assert "напомни в 18:00" in hints.REMIND_HINT


async def test_no_reminder_line_for_an_undated_an_all_day_or_a_far_item(guest, clock):
    assert await remind_line(guest, Item(ItemType.TASK, "созвон")) == ""
    assert await remind_line(guest, timed(clock, 1, all_day=True)) == ""
    assert await remind_line(guest, timed(clock, 5)) == ""


async def test_no_reminder_line_for_one_who_has_reminders(guest, clock):
    await guest.db.execute("INSERT INTO reminders (chat_id, text, due_at, created_at) VALUES (?, ?, ?, ?)",
                           (UID, "x", clock.now().isoformat(), clock.now().isoformat()))
    assert await remind_line(guest, timed(clock, 0)) == ""


async def test_the_owner_gets_the_reminder_line_too(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    assert await remind_line(e.ctx, timed(clock, 1)) == hints.REMIND_HINT  # the owner gets it too


# --- №3: a timetable typed by hand (a guest's) ---

async def schedule_line(ctx, text: str, kind: str = "text") -> str:
    return await hints.offer(ctx, "receipt", hints.Occasion(text, kind=kind))


async def test_three_timetable_lines_get_the_photo_line(student):
    assert await schedule_line(student, TIMETABLE) == SCHEDULE_HINT


async def test_the_word_timetable_gets_the_photo_line(student):
    assert await schedule_line(student, "скинь мне расписание на завтра") == SCHEDULE_HINT


async def test_no_photo_line_for_two_lines_a_file_his_classes_or_his_files(student):
    assert await schedule_line(student, "пн 10:00 матан\nвт 12:00 физика") == ""
    assert await schedule_line(student, "расписание", kind="photo") == ""
    await student.kv.set("classes", [{"day": "mon", "time": "10:00", "title": "матан"}])
    assert await schedule_line(student, TIMETABLE) == ""
    await student.kv.set("classes", [])
    await student.db.execute("INSERT INTO messages (chat_id, msg_id, date, kind) VALUES (?, ?, ?, ?)",
                             (UID, 1, datetime(2026, 10, 1, tzinfo=UTC).isoformat(), "doc"))
    assert await schedule_line(student, TIMETABLE) == ""
    assert not await student.kv.get(SCHEDULE_KEY)  # nothing spent


async def test_the_owner_never_gets_the_photo_line(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path), features=[MediaFeature()])
    assert await schedule_line(e.ctx, TIMETABLE) == ""


# --- №4: the markets (a guest's), through the real dispatcher ---

@pytest.fixture
async def live(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path)))
    await make_access(e, tmp_path)  # the prod guest packs: markets among them, off until his «включи»
    yield e
    await stopped(e)


# --- the hints are the person's own, never spent on someone else's message ---


async def test_take_back_waits_for_an_offer_in_flight(guest):
    """take_back and hint() share the person's lock: neither overwrites the other's SHOWN."""
    import asyncio

    started, release = asyncio.Event(), asyncio.Event()

    async def slow(_ctx, _event) -> bool:
        started.set()
        await release.wait()
        return True

    guest.discover[:] = [hints.Discover("state:hint:t1", "подсказка 1", "receipt"),
                         hints.Discover("state:hint:t2", "подсказка 2", "answer", trigger=slow)]
    pending = asyncio.create_task(hints.offer(guest, "answer", hints.Occasion()))
    await started.wait()
    back = asyncio.create_task(hints.take_back(guest, "state:hint:t1"))
    await asyncio.sleep(0)
    assert not back.done()  # waits for the offer in flight
    release.set()
    assert (await asyncio.gather(pending, back))[0] == "подсказка 2"


async def test_a_guest_never_gets_the_sheet_line_even_with_signup(db, clock, tmp_path):
    main = (await make_env(db, clock, data_dir=str(tmp_path))).ctx
    t = await past_first_day(main, tmp_path, features=[*load_features(("signup",))])
    assert all(d.key != "state:hint:signup.sheet" for d in t.discover)
    assert await hints.offer(t, "receipt", hints.Occasion(f"запись {SHEET}")) == ""
    await t.db.close()


async def test_a_guest_turns_the_markets_off_in_words_and_reads_off(live):
    t = await admit(live)
    await t.kv.set("markets_on", True)
    t.llm.responses["assistant"] = says("Предлагаю выключить.", action="setting", action_arg="markets_on false")
    await say(live, UID, "выключи рынки")
    proposal = next(m for m in reversed(live.session.named("SendMessage")) if "Поменять?" in (m.text or ""))
    assert proposal.text == "<b>Поменять?</b> рынки — выкл"
    await press(live, UID, next(b for b in buttons(proposal) if b.endswith(":y")))
    assert await t.kv.get("markets_on") is False


async def test_every_on_off_setting_of_a_guest_reads_on_or_off(live):
    """«рынки в утре — вкл», never «True»."""
    t = await admit(live)
    await t.kv.set("markets_on", True)
    t.llm.responses["assistant"] = says("Предлагаю.", action="setting", action_arg="market_morning false")
    await say(live, UID, "не присылай рынки в утре")
    proposal = next(m for m in reversed(live.session.named("SendMessage")) if "Поменять?" in (m.text or ""))
    assert proposal.text == "<b>Поменять?</b> рынки в утре — выкл"
    await press(live, UID, next(b for b in buttons(proposal) if b.endswith(":y")))
    assert await t.kv.get("market_morning") is False
    assert not any("False" in x or "True" in x for x in texts(live, UID))
