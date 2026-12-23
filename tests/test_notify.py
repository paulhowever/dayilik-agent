"""Quiet hours and the daily limit: `in_quiet_hours` as a table, the limit rolling over at the local midnight, and the
owner's rule that a ping he asked for (a «напомни» reminder, a watched sheet) ignores both. The notifier flows with a
whole message sit in test_flow.py / test_core_regressions.py; the boundaries and the rules live here."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from planner.services import reminders
from planner.services.notify import in_quiet_hours, ping_owner
from tests.fakes import CHAT, OWNER, make_env

MSK = ZoneInfo("Europe/Moscow")


def moment(hhmmss: str, day: int = 16) -> datetime:
    h, m, s = (int(x) for x in hhmmss.split(":"))
    return datetime(2026, 10, day, h, m, s, tzinfo=MSK)


@pytest.mark.parametrize(
    ("spec", "at", "quiet"),
    [
        # a window that wraps midnight (23:30-08:00): the start is inside, the end is outside
        ("23:30-08:00", "23:29:59", False),
        ("23:30-08:00", "23:30:00", True),
        ("23:30-08:00", "23:59:59", True),
        ("23:30-08:00", "00:00:00", True),
        ("23:30-08:00", "07:59:59", True),
        ("23:30-08:00", "08:00:00", False),
        ("23:30-08:00", "12:00:00", False),
        # a window inside one day
        ("13:00-15:00", "12:59:59", False),
        ("13:00-15:00", "13:00:00", True),
        ("13:00-15:00", "14:59:59", True),
        ("13:00-15:00", "15:00:00", False),
        # a window that starts at midnight
        ("00:00-07:00", "23:59:59", False),
        ("00:00-07:00", "00:00:00", True),
        ("00:00-07:00", "06:59:59", True),
        ("00:00-07:00", "07:00:00", False),
        # a window that ends at midnight: 00:00 itself is already awake
        ("23:00-00:00", "22:59:59", False),
        ("23:00-00:00", "23:00:00", True),
        ("23:00-00:00", "23:59:59", True),
        ("23:00-00:00", "00:00:00", False),
        # one-digit hours, as the setting allows them
        ("7:00-9:00", "08:00:00", True),
        ("7:00-9:00", "09:00:00", False),
        # equal bounds: the setting refuses them (tests/test_settings.py); a value stored before that is
        # read as no quiet hours at all
        ("22:00-22:00", "21:59:59", False),
        ("22:00-22:00", "22:00:00", False),
        ("22:00-22:00", "03:00:00", False),
    ],
)
def test_the_quiet_window_includes_its_start_and_excludes_its_end(spec, at, quiet):
    assert in_quiet_hours(moment(at), spec) is quiet


@pytest.fixture
async def env(db, clock):
    return await make_env(db, clock)


async def test_the_daily_limit_rolls_over_at_the_local_midnight(env):
    # 00:00 MSK is 21:00 of the day before in UTC: a limit counted in UTC would still be spent for another three hours
    await env.ctx.kv.set("quiet_hours", "03:00-04:00")  # awake at midnight
    await env.ctx.kv.set("push_limit", 2)
    notifier = env.ctx.notifier
    env.clock.set(moment("23:59:57"))
    assert await notifier.send("t", "раз") is not None
    assert await notifier.send("t", "два") is not None
    env.clock.set(moment("23:59:59"))
    assert await notifier.send_why("t", "три") == (None, "daily_limit")
    env.clock.set(moment("00:00:00", day=17))
    msg_id, reason = await notifier.send_why("t", "три, но уже завтра")
    assert msg_id is not None and reason is None
    days = [r["day"] for r in await env.ctx.db.fetchall("SELECT day FROM proactive_log WHERE sent = 1 ORDER BY id")]
    assert days == ["2026-10-16", "2026-10-16", "2026-10-17"]


@pytest.mark.parametrize(
    ("now", "limit"),
    [("23:45:00", 6), ("12:00:00", 0), ("23:45:00", 0)],
    ids=["quiet hours", "over the daily limit", "both"],
)
async def test_a_reminder_he_asked_for_goes_out_in_quiet_hours_and_over_the_daily_limit(env, now, limit):
    await env.ctx.kv.set("push_limit", limit)
    env.clock.set(moment(now))
    await reminders.add(env.ctx, "позвонить маме", moment(now) - timedelta(minutes=5), chat_id=CHAT, thread_id=10)
    # the control: an ordinary proactive message in the same minute is held back
    assert await env.ctx.notifier.send("t", "новость") is None
    assert await reminders.send_due(env.ctx) == 1
    assert [s.text for s in env.tg.sent] == ["⏰ позвонить маме"]
    # and it is not counted: a reminder is not a push
    assert await env.ctx.notifier.sent_today() == 0


async def test_a_reminder_missed_while_the_bot_was_down_is_sent_once_when_it_is_back(env):
    # Pinned: however old, a requested reminder is better late than lost (it stays `sent = 0` until Telegram took it).
    await reminders.add(env.ctx, "оплатить интернет", moment("18:00:00", day=14), chat_id=CHAT, thread_id=10)
    assert await reminders.send_due(env.ctx) == 1
    assert await reminders.send_due(env.ctx) == 0
    assert [s.text for s in env.tg.sent] == ["⏰ оплатить интернет"]


async def test_a_ping_he_asked_for_reaches_his_dm_in_quiet_hours_and_over_the_limit_and_costs_nothing(env):
    await env.ctx.kv.set("push_limit", 0)
    env.clock.set(moment("23:45:00"))
    msg_id = await ping_owner(env.ctx, "слот открылся", who="test")
    (ping,) = env.tg.sent
    assert ping.msg_id == msg_id and ping.chat_id == OWNER and ping.text == "слот открылся"
    rows = await env.ctx.db.fetchall("SELECT kind, sent, reason FROM proactive_log")
    assert [(r["kind"], r["sent"], r["reason"]) for r in rows] == [("ping:test", 1, "dm")]
    assert await env.ctx.notifier.sent_today() == 0


async def test_a_ping_that_fell_back_to_the_bot_topic_is_logged_as_bot(env):
    env.tg.fail_next("send", RuntimeError("Forbidden: bot can't initiate conversation"))
    before = await env.ctx.notifier.sent_today()
    await ping_owner(env.ctx, "слот открылся", who="sheetwatch")
    rows = await env.ctx.db.fetchall("SELECT kind, sent, reason FROM proactive_log")
    assert [(r["kind"], r["sent"], r["reason"]) for r in rows] == [("ping:sheetwatch", 1, "bot")]
    assert await env.ctx.notifier.sent_today() == before
