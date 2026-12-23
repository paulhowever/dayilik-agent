"""One first morning: right after «Согласен» the guest
gets his first morning at once. In the quiet hours it waits in the outbox, and the regular morning job must not come
on top of it: two mornings that day. The job sends no second morning on a day one was delivered or queued; the next
day is the job's again. Late in the evening, in quiet hours that end the next day, no first morning is queued at
all: it would go out for a day that is over."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from planner.features import load_features
from planner.features.proactive import ProactiveFeature
from planner.models import Item, ItemStatus, ItemType
from planner.scheduler import Scheduler
from tests.integration.harness import Live
from tests.integration.test_briefs import add, at_fire_time
from tests.integration.test_guest_edges import UID, admit, guest_live

MSK = ZoneInfo("Europe/Moscow")
FRIDAY = date(2026, 10, 16)


async def opens_with_deeds(live: Live, *days: date) -> None:
    """Every person approved from now on starts with a deed on each of these days: his morning has a plan to say."""
    open_tenant = live.ctx.access.open_tenant

    async def opened(uid: int):
        ctx = await open_tenant(uid)
        for n, day in enumerate(days):
            await ctx.items.insert(Item(type=ItemType.TASK, title=f"купить хлеб {n}", topic="summary",
                                        status=ItemStatus.ACTIVE, all_day=True,
                                        start_at=datetime.combine(day, time(0), tzinfo=MSK)))
        return ctx

    live.ctx.access.open_tenant = opened


def mornings(live: Live, *, since: int = 0) -> list[str]:
    return [t for t in live.api.texts(chat=UID, since=since) if t.startswith("☀️")]


async def queued(guest) -> int:
    return int(await guest.db.fetchval("SELECT COUNT(*) FROM outbox WHERE kind = 'morning'") or 0)


def jobs_of(guest) -> Scheduler:
    sched = Scheduler(guest)
    sched.jobs = ProactiveFeature().jobs()
    return sched


async def test_first_morning_once(make_live, tmp_path):
    """Consent at 02:00, in his quiet hours: the first morning is queued, goes out when they end, and the job at
    10:00 sends no second one."""
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await opens_with_deeds(live, FRIDAY, FRIDAY + timedelta(days=1))
    live.clock.set(datetime(2026, 10, 16, 2, 0, tzinfo=MSK))
    mark = live.api.mark()
    guest = await admit(live, UID)
    assert mornings(live, since=mark) == [] and await queued(guest) == 1  # waits for the quiet hours to end

    live.clock.set(datetime(2026, 10, 16, 8, 0, tzinfo=MSK))
    await guest.notifier.flush_outbox()
    assert len(mornings(live, since=mark)) == 1 and await queued(guest) == 0

    await at_fire_time(live, jobs_of(guest), "proactive.morning")
    assert live.clock.now() == datetime(2026, 10, 16, 10, 0, tzinfo=MSK)
    assert len(mornings(live, since=mark)) == 1  # the job found the day's morning already delivered

    # the next day is the job's: its own morning, once
    live.clock.set(live.clock.now() + timedelta(minutes=1))
    await at_fire_time(live, jobs_of(guest), "proactive.morning")
    assert live.clock.now() == datetime(2026, 10, 17, 10, 0, tzinfo=MSK)
    assert len(mornings(live, since=mark)) == 2


async def test_first_morning_at_noon_is_now_and_the_next_day_has_its_own(make_live, tmp_path):
    """Consent at 12:00, after the job's hour: the first morning goes now, the job adds none that day, and the
    next day's morning comes as before."""
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await opens_with_deeds(live, FRIDAY, FRIDAY + timedelta(days=1))
    assert live.clock.now() == datetime(2026, 10, 16, 12, 0, tzinfo=MSK)
    mark = live.api.mark()
    guest = await admit(live, UID)
    assert len(mornings(live, since=mark)) == 1 and await queued(guest) == 0

    (job,) = [j for j in ProactiveFeature().jobs() if j.id == "proactive.morning"]
    await job.func(guest)  # the job again the same day (a restart's catch-up, a changed morning_time)
    assert len(mornings(live, since=mark)) == 1

    await at_fire_time(live, jobs_of(guest), "proactive.morning")
    assert live.clock.now() == datetime(2026, 10, 17, 10, 0, tzinfo=MSK)
    assert len(mornings(live, since=mark)) == 2


async def test_a_late_evening_consent_does_not_eat_the_next_morning(make_live, tmp_path):
    """Consent at 23:40, in his quiet hours that end the next day: a first morning queued now would go out at 08:00
    as «План на пт, 16 окт» — a day that is over. None is queued; the job's morning at 10:00 is his first, for
    the day it is."""
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await opens_with_deeds(live, FRIDAY, FRIDAY + timedelta(days=1))
    live.clock.set(datetime(2026, 10, 16, 23, 40, tzinfo=MSK))
    mark = live.api.mark()
    guest = await admit(live, UID)
    assert mornings(live, since=mark) == [] and await queued(guest) == 0

    live.clock.set(datetime(2026, 10, 17, 8, 0, tzinfo=MSK))
    await guest.notifier.flush_outbox()
    assert mornings(live, since=mark) == []
    await at_fire_time(live, jobs_of(guest), "proactive.morning")
    assert live.clock.now() == datetime(2026, 10, 17, 10, 0, tzinfo=MSK)
    (morning,) = mornings(live, since=mark)
    assert "сб, 17 окт" in morning
    assert not [t for t in live.api.texts(chat=UID) if "16 окт" in t]  # never a morning of the day that was over


async def test_a_consent_after_midnight_in_the_quiet_hours_gets_that_days_morning_once(make_live, tmp_path):
    """Consent at 00:30: the quiet hours end the same day, so the first morning waits for 08:00 and is that day's;
    the job at 10:00 adds none (as at 02:00, test_first_morning_once)."""
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await opens_with_deeds(live, FRIDAY + timedelta(days=1))
    live.clock.set(datetime(2026, 10, 17, 0, 30, tzinfo=MSK))
    mark = live.api.mark()
    guest = await admit(live, UID)
    assert mornings(live, since=mark) == [] and await queued(guest) == 1

    live.clock.set(datetime(2026, 10, 17, 8, 0, tzinfo=MSK))
    await guest.notifier.flush_outbox()
    await at_fire_time(live, jobs_of(guest), "proactive.morning")
    assert live.clock.now() == datetime(2026, 10, 17, 10, 0, tzinfo=MSK)
    (morning,) = mornings(live, since=mark)
    assert "сб, 17 окт" in morning


def test_quiet_hours_that_end_another_day():
    from planner.services.access.decisions import quiet_till_another_day

    def at(h: int, m: int) -> datetime:
        return datetime(2026, 10, 16, h, m, tzinfo=MSK)

    spec = "23:30-08:00"
    assert [quiet_till_another_day(at(h, m), spec) for h, m in ((23, 29), (23, 30), (23, 59), (0, 0), (7, 59), (8, 0),
                                                                (12, 0))] == [False, True, True, False, False,
                                                                              False, False]
    assert not quiet_till_another_day(at(2, 0), "01:00-07:00")  # a window that does not wrap ends the same day


async def test_the_owners_morning_job_is_as_it_was(make_live):
    """The day marker holds back only a person's job: the owner's morning job sends a morning each time it runs
    (morning_time moved later after the morning went: a second one comes)."""
    from planner.features.proactive.feature import morning_job

    live = await make_live(features=[ProactiveFeature()])  # markets would go to the network
    await add(live, "созвон", live.clock.today(), hour=15)
    mark = live.api.mark()
    await morning_job(live.ctx)
    once = [t for t in live.api.texts(since=mark) if t.startswith("☀️")]
    await morning_job(live.ctx)
    twice = [t for t in live.api.texts(since=mark) if t.startswith("☀️")]
    assert len(once) == 1 and len(twice) == 2


EMPTY_LINE = "Утро: на сегодня ничего со сроком. Напиши дело с датой — пришлю его в утре."


async def test_an_empty_guest_gets_the_welcome_not_a_morning(make_live, tmp_path):
    """No deeds at «Согласен»: the welcome (it invites the first deed), no morning, no empty-morning line."""
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    mark = live.api.mark()
    await admit(live, UID)
    texts = live.api.texts(chat=UID, since=mark) + [m.text for m in live.api.edits(since=mark) if m.chat_id == UID]
    assert any(t.startswith("Готово, это твой планер.\nНастроил:") for t in texts)
    assert mornings(live, since=mark) == [] and EMPTY_LINE not in texts


async def test_a_guest_with_a_deed_gets_the_morning_not_the_invitation(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await opens_with_deeds(live, FRIDAY)
    mark = live.api.mark()
    await admit(live, UID)
    assert len(mornings(live, since=mark)) == 1


async def test_the_empty_morning_line_comes_once_in_a_lifetime(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    mark = live.api.mark()
    guest = await admit(live, UID)
    await at_fire_time(live, jobs_of(guest), "proactive.morning")
    assert live.api.texts(chat=UID, since=mark).count(EMPTY_LINE) == 1
    await at_fire_time(live, jobs_of(guest), "proactive.morning")  # the next day: silence, as for the owner
    assert live.api.texts(chat=UID, since=mark).count(EMPTY_LINE) == 1


async def test_a_guest_with_one_undated_deed_gets_the_honest_line(make_live, tmp_path):
    """An undated deed is never in the morning (the owner's rule), so his morning is empty; the line says
    what the morning holds, not «в плане пока пусто», and lists nothing."""
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    mark = live.api.mark()
    guest = await admit(live, UID)
    await guest.items.insert(Item(type=ItemType.TASK, title="купить молоко", topic="summary",
                                  status=ItemStatus.ACTIVE))
    await at_fire_time(live, jobs_of(guest), "proactive.morning")
    sent = live.api.texts(chat=UID, since=mark)
    assert sent.count(EMPTY_LINE) == 1 and mornings(live, since=mark) == []
    assert not any("пока пусто" in t or "купить молоко" in t for t in sent)


async def test_the_owners_empty_morning_stays_silent(make_live):
    from planner.features.proactive.feature import morning_job

    live = await make_live(features=[ProactiveFeature()])
    mark = live.api.mark()
    await morning_job(live.ctx)
    assert EMPTY_LINE not in live.api.texts(since=mark)
