"""Telegram's 429 and the pace of the sends: a morning refused once goes out
on the second attempt, one refused twice waits in the outbox and comes exactly once, an answer is not lost and does not
stand in line behind everyone's morning, and the owner reads one summary of failing jobs, not a line per guest.

No test sleeps: conftest gives every test a pace on virtual time (tests.fakes.VirtualTime)."""

import asyncio
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import SendMessage

from planner import tg
from planner.bot.errors import GUEST_ERROR
from planner.features import load_features
from planner.features.base import JobSpec
from planner.features.proactive import ProactiveFeature
from planner.models import Item, ItemStatus, ItemType
from planner.packs import guest_jobs
from planner.scheduler import Scheduler
from tests.integration.harness import Live
from tests.integration.test_first_morning import FRIDAY, mornings, opens_with_deeds, queued
from tests.integration.test_guest_edges import UID, SIS, admit, guest_live, say_as

MSK = ZoneInfo("Europe/Moscow")
NEXT = FRIDAY + timedelta(days=1)


def flood(seconds: int = 5) -> TelegramRetryAfter:
    return TelegramRetryAfter(method=SendMessage(chat_id=UID, text="x"), message="Too Many Requests",
                              retry_after=seconds)


async def guest_at_ten(make_live, tmp_path, uid: int = UID):
    """A guest on the morning after his first day, 10:00, with a deadline the morning lists; his jobs."""
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await opens_with_deeds(live, FRIDAY, NEXT)
    guest = await admit(live, uid)
    await guest.items.insert(Item(type=ItemType.DEADLINE, title="курсач", topic="summary", status=ItemStatus.ACTIVE,
                                  all_day=True, start_at=datetime.combine(NEXT, time(0), tzinfo=MSK)))
    live.clock.set(datetime.combine(NEXT, time(10), tzinfo=MSK))
    return live, guest, jobs(live, guest)


def jobs(live: Live, guest) -> Scheduler:
    sched = Scheduler(guest, shared=live.ctx.scheduler)
    sched.jobs = guest_jobs(guest.features)
    return sched


async def run(sched: Scheduler, job_id: str) -> None:
    await sched._runner(next(j for j in sched.jobs if j.id == job_id))()


def to_owner(live: Live, mark: int) -> list[str]:
    return [t for t in live.api.texts(since=mark) if "задача" in t]


async def test_a_429_on_the_morning_goes_out_on_the_second_attempt(make_live, tmp_path, virtual_time):
    live, guest, sched = await guest_at_ten(make_live, tmp_path)
    mark = live.api.mark()
    live.api.session.fail_next("SendMessage", flood(7))
    await run(sched, "proactive.morning")
    assert len(mornings(live, since=mark)) == 1 and await queued(guest) == 0
    assert 7 in virtual_time.slept  # what Telegram asked for, not less


async def test_a_morning_refused_twice_waits_in_the_outbox_and_comes_once(make_live, tmp_path):
    live, guest, sched = await guest_at_ten(make_live, tmp_path)
    mark = live.api.mark()
    for _ in range(2):
        live.api.session.fail_next("SendMessage", flood())
    await run(sched, "proactive.morning")
    assert mornings(live, since=mark) == [] and await queued(guest) == 1
    await live.ctx.scheduler.report_people()
    assert to_owner(live, mark) == []  # it waits, it did not fail

    await run(sched, "proactive.morning")  # a second run of the day builds no second one
    assert await queued(guest) == 1
    await run(sched, "proactive.deadlines")  # and what the waiting morning lists is not sent on its own
    assert live.api.texts(chat=UID, since=mark) == []
    (morning,) = [j for j in sched.jobs if j.id == "proactive.morning"]
    live.clock.set(live.clock.now() + timedelta(minutes=10))
    assert morning.after_start is not None
    await morning.after_start(guest)  # nor does the catch-up of a restart
    assert await queued(guest) == 1

    for _ in range(2):  # still refused: the row stays, the job does not fail
        live.api.session.fail_next("SendMessage", flood())
    await run(sched, "core.outbox")
    assert mornings(live, since=mark) == [] and await queued(guest) == 1
    await run(sched, "core.outbox")
    await run(sched, "core.outbox")
    assert len(mornings(live, since=mark)) == 1 and await queued(guest) == 0


async def test_the_owners_morning_refused_twice_comes_once_and_is_no_failure(make_live):
    live = await make_live(features=[ProactiveFeature()])
    await live.ctx.items.insert(Item(type=ItemType.DEADLINE, title="курсач", topic="summary", all_day=True,
                                     status=ItemStatus.ACTIVE,
                                     start_at=datetime.combine(FRIDAY, time(0), tzinfo=MSK)))
    mark = live.api.mark()
    sched = Scheduler(live.ctx)
    (spec,) = [j for f in live.ctx.features for j in f.jobs() if j.id == "proactive.morning"]
    for _ in range(2):
        live.api.session.fail_next("SendMessage", flood())
    await sched._runner(spec)()
    assert live.api.texts(since=mark) == [] and await queued(live.ctx) == 1
    assert await live.ctx.notifier.flush_outbox() == 1
    assert await live.ctx.notifier.flush_outbox() == 0
    assert len([t for t in live.api.texts(since=mark) if t.startswith("☀️")]) == 1


async def test_a_long_429_is_not_waited_out_the_morning_goes_to_the_outbox(make_live, tmp_path, virtual_time):
    live, guest, sched = await guest_at_ten(make_live, tmp_path)
    live.api.session.fail_next("SendMessage", flood(3600))
    await run(sched, "proactive.morning")
    assert await queued(guest) == 1 and 3600 not in virtual_time.slept


async def test_a_message_that_may_not_wait_is_still_refused(make_live, tmp_path):
    """defer=False (the caller keeps its own copy: the mail digest, a market alert): nothing is queued."""
    _, guest, _ = await guest_at_ten(make_live, tmp_path)
    with pytest.raises(TelegramRetryAfter):
        guest.tg.bot.session.fail_next("SendMessage", flood(3600))
        await guest.notifier.send("markets_alert", "x", defer=False)
    assert await guest.db.fetchval("SELECT COUNT(*) FROM outbox") == 0


async def test_a_silent_line_refused_twice_is_the_callers_to_try_again(make_live):
    live = await make_live()
    live.api.session.fail_next("SendMessage", flood(3600))
    assert await live.ctx.notifier.send_silent("deploy", "x") is None
    assert await live.ctx.notifier.send_silent("deploy", "x") is not None


async def test_an_answer_refused_once_reaches_the_person(make_live, tmp_path):
    live, _, _ = await guest_at_ten(make_live, tmp_path)
    mark = live.api.mark()
    live.api.session.fail_next("SendMessage", flood(2))
    await say_as(live, UID, "что у меня завтра?")
    (answer,) = live.api.texts(chat=UID, since=mark)
    assert answer != GUEST_ERROR


async def test_an_answer_does_not_wait_behind_everyones_morning(make_live):
    live = await make_live()
    order: list[str] = []
    tg.PACE.tokens = 0

    async def turn(whose: str):
        await tg.PACE.turn()
        order.append(whose)

    async def burst(ctx):
        await asyncio.gather(*(turn("утро") for _ in range(60)))

    async def answer():
        while not order:  # noqa: ASYNC110 - the burst is already on its way
            await asyncio.sleep(0)
        await turn("ответ")

    runner = Scheduler(live.ctx)._runner(JobSpec("t.burst", burst, interval_seconds=60))
    await asyncio.gather(runner(), answer())
    assert len(order) == 61 and order.index("ответ") <= 3


# --- the pace itself -----------------------------------------------------------------------------------------


async def test_a_hundred_sends_at_once_stay_under_telegrams_thirty_a_second(virtual_time):
    at: list[float] = []

    async def one():
        await tg.PACE.turn()
        at.append(virtual_time.now)

    await asyncio.gather(*(one() for _ in range(100)))
    assert max(sum(1 for t in at if s <= t < s + 1) for s in at) <= 30
    assert 3 <= max(at) <= 5  # and no slower than it has to be


async def test_a_lone_send_does_not_wait(virtual_time):
    await tg.PACE.turn()
    assert virtual_time.slept == []


async def test_a_cancelled_send_leaves_the_line():
    tg.PACE.tokens = 0
    task = asyncio.create_task(tg.PACE.turn())
    await asyncio.sleep(0)
    assert tg.PACE.waiting
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert not tg.PACE.waiting


# --- one summary for the owner -------------------------------------------------------------------------------


async def test_guests_failing_jobs_are_one_summary_to_the_owner(make_live, tmp_path, monkeypatch):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guests = [await admit(live, uid) for uid in (UID, SIS)]
    state = {"fail": True}

    async def work(ctx):
        if state["fail"]:
            raise ValueError("boom")

    async def other(ctx):
        if state["fail"] and ctx is guests[0]:
            raise KeyError("x")

    timers: list = []
    monkeypatch.setattr(live.ctx.scheduler.sched, "add_job", lambda func, at, **kw: timers.append(at.run_date))
    mark = live.api.mark()

    async def everyone():
        for guest in guests:
            for job in (JobSpec("t.job", work, interval_seconds=60), JobSpec("t.other", other, interval_seconds=60)):
                await jobs(live, guest)._runner(job)()

    await everyone()
    await everyone()  # once a day per guest and job, as before
    assert to_owner(live, mark) == []  # held a minute for the others
    assert timers[0] == live.clock.now() + timedelta(seconds=60)
    await live.ctx.scheduler.report_people()
    (line,) = to_owner(live, mark)
    assert line.splitlines() == ["⚠️ задача t.job упала у 2 человек: ValueError",
                                 f"⚠️ задача {UID}:t.other упала: KeyError"]

    state["fail"], mark = False, live.api.mark()
    await everyone()
    await live.ctx.scheduler.report_people()
    (line,) = to_owner(live, mark)
    assert line.splitlines() == ["✅ задача t.job снова работает у 2 человек",
                                 f"✅ задача {UID}:t.other снова работает"]
    await live.ctx.scheduler.report_people()
    assert len(to_owner(live, mark)) == 1
