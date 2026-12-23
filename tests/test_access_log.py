"""«Кто заглядывал»: a guest's ticket is one row of his own base, never its text; he
sees his rows in /memory and the Mini App, another guest and the owner never do; an old base gets the table."""


from planner.services import access_log, tickets
from planner.storage import user_dir
from tests.integration.conftest import make_live  # noqa: F401 - the fixture
from tests.integration.test_guest_edges import say_as
from tests.test_tickets import UID, GUEST_MARK, bug, live_guest


async def test_a_guests_ticket_is_exactly_one_row_without_its_text(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    await tickets.write(guest, tickets.Complaint(f"{GUEST_MARK} утро пустое", quoted=GUEST_MARK))
    rows = await guest.db.fetchall("SELECT * FROM access_log")
    assert len(rows) == 1
    (r,) = rows
    assert (r["who"], r["what"], r["ticket"], r["told"], r["why"]) == ("owner", "ticket", 1, 1, "")
    assert GUEST_MARK not in str(tuple(r))
    assert await live.ctx.db.fetchall("SELECT * FROM access_log") == []  # not in the owner's base


async def test_the_owners_own_ticket_is_no_row(make_live, tmp_path):  # noqa: F811
    live, _ = await live_guest(make_live, tmp_path)
    await tickets.write(live.ctx, tickets.Complaint("проверка"))
    assert await live.ctx.db.fetchall("SELECT * FROM access_log") == []


async def test_only_the_bug_he_sent_is_a_row(make_live, tmp_path):  # noqa: F811
    """The preview alone sends nothing: no row until his button (services/tickets)."""
    live, guest = await live_guest(make_live, tmp_path)
    await say_as(live, UID, "/bug утро пустое")
    assert await guest.db.fetchall("SELECT * FROM access_log") == []
    await bug(live, "/bug ещё раз", data=tickets.ONLY)
    assert len(await guest.db.fetchall("SELECT * FROM access_log")) == 1


async def test_memory_says_who_looked_his_own_rows_only(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    assert "никто" in await access_log.summary(guest)
    await tickets.write(guest, tickets.Complaint("раз"))
    said = await access_log.summary(guest)
    assert "1 раз" in said and "тикет 1" in said
    assert await access_log.lines(guest) == [f"{live.clock.now():%d.%m} — тикет 1: файл ушёл владельцу"]
    assert (user_dir(tmp_path, UID) / "planner.db").exists()  # his base: /forget's rmtree takes the rows


async def test_a_peek_row_reads_with_its_reason(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    await access_log.record(guest.db, live.clock.now(), who="maintainer", what="base", why="утро не пришло", ticket=3)
    (text,) = await access_log.lines(guest)
    assert text.endswith("сопровождающий по просьбе владельца открыл твою базу: утро не пришло (тикет 3)")


async def test_rows_older_than_ninety_days_are_not_shown(make_live, tmp_path):  # noqa: F811
    from datetime import timedelta

    live, guest = await live_guest(make_live, tmp_path)
    await access_log.record(guest.db, live.clock.now() - timedelta(days=91), who="owner", what="base", why="давно")
    assert await access_log.lines(guest) == []


async def test_his_memory_command_ends_with_who_looked_the_owners_does_not(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    await tickets.write(guest, tickets.Complaint("раз"))
    mark = live.api.mark()
    await say_as(live, UID, "/memory")
    (said,) = live.api.texts(chat=UID, since=mark)
    assert "Кто заглядывал" in said and "тикет 1" in said
    mark = live.api.mark()
    await say_as(live, UID, "/memory clear")
    assert "Кто заглядывал" not in live.api.texts(chat=UID, since=mark)[-1]
    from tests.integration.harness import OWNER, private

    mark = live.api.mark()
    await live.say("/memory", chat=private(OWNER), thread=None)
    owners = live.api.texts(chat=OWNER, since=mark)
    assert owners and all("Кто заглядывал" not in t for t in owners)


# --- a look by deploy/peek.sh is told to him once, outside his quiet hours ---

async def peeked(guest, why: str = "утро не пришло", ticket: int | None = 3) -> None:
    """What deploy/peek.sh writes: told = 0."""
    await access_log.record(guest.db, guest.clock.now(), who="maintainer", what="base", why=why, ticket=ticket)


async def test_a_peek_is_told_once_with_its_reason(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    await peeked(guest, why="утро <не> пришло")
    mark = live.api.mark()
    assert await access_log.tell_all(live.ctx) == 1
    (said,) = live.api.texts(chat=UID, since=mark)
    assert said == ("Сопровождающий по просьбе владельца открыл твою базу: утро &lt;не&gt; пришло (тикет 3).\n"
                    "Список — /memory.")
    mark = live.api.mark()
    assert await access_log.tell_all(live.ctx) == 0
    assert live.api.texts(chat=UID, since=mark) == []


async def test_in_his_quiet_hours_the_line_waits_for_the_next_run(make_live, tmp_path):  # noqa: F811
    from datetime import timedelta

    live, guest = await live_guest(make_live, tmp_path)
    await guest.kv.set("quiet_hours", "11:00-13:00")  # 12:00 now
    await peeked(guest)
    mark = live.api.mark()
    assert await access_log.tell_all(live.ctx) == 0
    assert live.api.texts(chat=UID, since=mark) == []
    live.clock.set(live.clock.now() + timedelta(hours=2))
    assert await access_log.tell_all(live.ctx) == 1
    assert len(live.api.texts(chat=UID, since=mark)) == 1


async def test_a_ticket_he_sent_is_not_told_again_and_the_owner_hears_nothing(make_live, tmp_path):  # noqa: F811
    live, guest = await live_guest(make_live, tmp_path)
    await tickets.write(guest, tickets.Complaint("раз"))
    mark = live.api.mark()
    assert await access_log.tell_all(live.ctx) == 0
    assert live.api.texts(since=mark) == []


async def test_the_hourly_job_tells_a_person_and_never_runs_on_the_owners_base(make_live, tmp_path):  # noqa: F811
    from planner.scheduler import _looks_job

    live, guest = await live_guest(make_live, tmp_path)
    await peeked(guest)
    await access_log.record(live.ctx.db, live.clock.now(), who="owner", what="base", why="своя")
    mark = live.api.mark()
    await _looks_job(live.ctx)
    assert live.api.texts(since=mark) == []
    await _looks_job(guest)
    assert (await guest.db.fetchone("SELECT told FROM access_log"))["told"] == 1


async def test_through_the_real_schedule_a_peek_reaches_him_after_quiet_hours_over_ten(db, clock, tmp_path):
    """Quiet hours 01:00-10:30 cover the 10:00 access job. A week of the real schedule (the owner's 10:00
    job and every interval job of his, hour by hour) must still tell him, at the first hour after his quiet hours."""
    from datetime import timedelta

    from apscheduler.triggers.interval import IntervalTrigger

    from planner.scheduler import CORE_JOBS, Scheduler, tenant_core_jobs
    from planner.tenants import Tenants
    from tests.fakes import make_env
    from tests.test_tenants import tenant_of

    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    tenants = Tenants(e.ctx)
    e.ctx.tenants = tenants
    sched = Scheduler(e.ctx)
    e.ctx.scheduler = sched
    await sched.start(list(CORE_JOBS))
    try:
        tenants.add(t)
        await tenants.schedule(t, tenant_core_jobs())
        await t.kv.set("quiet_hours", "01:00-10:30")
        start = clock.now().replace(hour=1, minute=0, second=0, microsecond=0) + timedelta(days=1)  # his night
        clock.set(start)
        await peeked(t)
        told_at = None
        for hour in range(7 * 24):
            clock.set(start + timedelta(hours=hour))
            if clock.now().hour == 10:
                await _access_daily(e.ctx)
            for job in sched.sched.get_jobs():
                if job.id.startswith(f"{t.owner.id}:") and isinstance(job.trigger, IntervalTrigger):
                    await job.func()
            if told_at is None and any("открыл твою базу" in s.text for s in t.tg.sent):
                told_at = clock.now()
        assert told_at is not None and told_at.hour == 11 and told_at.date() == start.date()
        assert sum("открыл твою базу" in s.text for s in t.tg.sent) == 1
    finally:
        sched.shutdown()
        await t.db.close()


async def _access_daily(main) -> None:
    """The 10:00 access job as the scheduler runs it (core.access): without an Access facade here, its part for the
    looks is all there is to run."""
    if main.access is not None:
        await main.access.daily()
