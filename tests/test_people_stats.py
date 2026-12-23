"""What the owner sees of the other people is numbers, never content.

A person's counters come from his usage_events and llm_tokens only; a command or a button prefix the code does not
register is «другое»; a name is shown only when three people used it; the daily row in common.db has no uid, no
name, no text, and its activity numbers only on a day with three people in; /forget does not touch it."""

import re
from datetime import timedelta
from pathlib import Path

import pytest

from planner.services import people_stats
from planner.services.people_stats import (
    FLOOR,
    GATED,
    OTHER,
    PeopleDaily,
    cost_microusd,
    features,
    person,
    write_day,
)
from tests.fakes import make_env
from tests.test_access import UID, UID2, env, let_in, press, say  # noqa: F401 - env: a fixture

UID3 = 5550003
GUEST_TABLES = {"usage_events", "llm_tokens"}
COMMON_TABLES = {"users", "people_daily"}
_TABLE = re.compile(r"\b(?:FROM|JOIN|INTO|(?<!DO )UPDATE|TABLE(?: IF NOT EXISTS)?)\s+(\w+)", re.IGNORECASE)


class Spy:
    """Every SQL a database ran, to see which tables a reader touched."""

    def __init__(self, db, monkeypatch) -> None:
        self.sql: list[str] = []
        for name in ("execute", "executemany", "fetchone", "fetchall", "fetchval"):
            real = getattr(db, name)

            async def call(sql, *args, _real=real, **kw):
                self.sql.append(sql)
                return await _real(sql, *args, **kw)

            monkeypatch.setattr(db, name, call)

    def tables(self) -> set[str]:
        return {t.lower() for sql in self.sql for t in _TABLE.findall(sql)}


@pytest.fixture
async def solo(db, clock, tmp_path):
    return await make_env(db, clock, calendar=False, data_dir=str(tmp_path))


async def three_in(e):
    await e.ctx.kv.set("max_users", 5)
    return [await let_in(e, uid) for uid in (UID, UID2, UID3)]


# --- one person's counters ---

async def test_person_counts_his_events_tokens_and_money(solo, clock):
    ctx, today = solo.ctx, clock.today()
    for kind, key in [("capture", "recorded"), ("capture", "recorded"), ("assistant", "question"),
                      ("error", "keyerror_text"), ("model", "refused"), ("limit", "tokens"), ("brief", "morning")]:
        await ctx.metrics.note(kind, key)
    await ctx.usage.add_tokens(today, "claude-haiku-5-5", 1_000_000, 1_000_000)
    old = today - timedelta(days=20)  # outside the window: not his last two weeks
    await ctx.usage.add_tokens(old, "claude-haiku-5-5", 5_000_000, 0)

    got = await person(ctx, today - timedelta(days=13), today)
    assert (got.days, got.records, got.questions) == (1, 2, 1)
    assert (got.errors, got.refused, got.limit_hits) == (1, 1, 1)
    assert got.tokens == 2_000_000
    assert got.cost_microusd == 600_000  # $0.10 in + $0.50 out per million
    assert got.base_bytes == 0  # an in-memory base has no file


def test_cost_reads_the_model_behind_a_gateway_and_prices_cache_hits_apart():
    assert cost_microusd("anthropic/claude-haiku-5-5", 1_000_000, 0, 0) == 100_000
    assert cost_microusd("claude-haiku-5-5", 1_000_000, 0, 1_000_000) == 10_000  # all from the cache
    assert cost_microusd("claude-sonnet-5-5", 0, 1_000_000, 0) == 10_000_000
    assert cost_microusd("GigaChat-2-Max", 1_000_000, 1_000_000, 0) == 0  # no USD price: tokens only


async def test_person_reads_only_usage_events_and_llm_tokens(solo, clock, monkeypatch):
    spy = Spy(solo.ctx.db, monkeypatch)
    await person(solo.ctx, clock.today() - timedelta(days=13), clock.today())
    await features([solo.ctx], clock.today() - timedelta(days=29), clock.today())
    assert spy.sql and spy.tables() <= GUEST_TABLES


def test_the_module_names_no_table_with_content():
    source = Path(people_stats.__file__).read_text(encoding="utf-8")
    sql = re.compile(r"\b(?:FROM|JOIN|INTO|(?<!DO )UPDATE|TABLE IF NOT EXISTS)\s+(\w+)")  # its SQL is upper-case
    assert {t.lower() for t in sql.findall(source)} == GUEST_TABLES | {"people_daily"}
    for table in ("items", "messages", "captures", "turns", "facts", "kv"):
        assert not re.search(rf"\b(?:FROM|JOIN|INTO|UPDATE)\s+{table}\b", source), table


# --- what the people use: registered names only, three people at least ---

async def test_a_stranger_s_own_command_and_button_are_other_and_never_named(env):  # noqa: F811
    people = await three_in(env)
    for uid in (UID, UID2, UID3):
        await say(env, uid, "/dd")
        await say(env, uid, "/xyz_secret")
    for ctx in people:
        await ctx.metrics.note("button", "zz")  # what UsageMiddleware writes for a press of «zz:…»
    for ctx in people[:2]:
        await ctx.metrics.note("button", "c")  # a real prefix, but two people only

    today = env.ctx.clock.today()
    used = await features(people, today - timedelta(days=29), today)
    assert used["command:dd"] == 3
    assert used[OTHER] == 3
    assert "button:c" not in used, "a name two people used is them, not a total"
    assert not any("xyz" in name or "zz" in name or "secret" in name for name in used)


# --- the daily row in common.db ---

async def daily_row(e, day) -> dict:
    row = await e.access.repo.db.fetchone("SELECT * FROM people_daily WHERE day = ?", (day.isoformat(),))
    assert row is not None
    return dict(row)


async def test_with_two_people_the_row_holds_no_activity_and_nobody(env, monkeypatch):  # noqa: F811
    people = [await let_in(env, uid) for uid in (UID, UID2)]
    for ctx in people:
        await ctx.metrics.note("capture", "recorded")
    spy = Spy(env.access.repo.db, monkeypatch)
    today = env.ctx.clock.today()
    await write_day(env.access, today)

    row = await daily_row(env, today)
    assert set(row) == {"day", "people", "joined", "gone", "queued", "consent_replies", *GATED}
    assert (row["people"], row["joined"], row["gone"], row["queued"]) == (2, 2, 0, 0)
    assert all(row[name] is None for name in GATED), "two people's numbers are two people"
    assert all(isinstance(v, int) or v is None for k, v in row.items() if k != "day")
    assert UID not in row.values() and UID2 not in row.values()
    assert spy.tables() <= COMMON_TABLES


async def test_with_three_people_the_row_holds_their_totals(env):  # noqa: F811
    people = await three_in(env)
    today = env.ctx.clock.today()
    for ctx in people:
        await ctx.metrics.note("capture", "recorded")
        await ctx.usage.add_tokens(today, "claude-haiku-5-5", 1_000_000, 0)
    await people[0].metrics.note("assistant", "question")
    await write_day(env.access, today)

    row = await daily_row(env, today)
    assert (row["people"], row["active"], row["records"]) == (3, 3, 3)
    assert (row["tokens"], row["cost_microusd"]) == (3_000_000, 300_000)
    assert row["questions"] is None, "one person's questions are his, three people in or not"
    assert (row["errors"], row["refused"], row["limit_hits"]) == (0, 0, 0)  # nobody's: a zero is no one's number


async def test_three_in_but_one_active_keeps_none_of_his_numbers(env):  # noqa: F811
    people = await three_in(env)
    today = env.ctx.clock.today()
    await people[0].metrics.note("capture", "recorded")
    await people[0].usage.add_tokens(today, "claude-haiku-5-5", 1_000_000, 1_000)
    await write_day(env.access, today)

    row = await daily_row(env, today)
    assert row["people"] == 3
    assert all(row[name] is None for name in ("active", "records", "tokens", "cost_microusd")), row


async def test_people_who_came_after_the_day_are_not_its_people(env):  # noqa: F811
    await three_in(env)  # all three agreed today
    yesterday = env.ctx.clock.today() - timedelta(days=1)
    await write_day(env.access, yesterday)
    row = await daily_row(env, yesterday)
    assert (row["people"], row["joined"]) == (0, 0)
    assert all(row[name] is None for name in GATED)


async def test_joined_and_gone_are_the_day_s_events_even_after_a_forget(env):  # noqa: F811
    await let_in(env, UID)
    await say(env, UID, "/forget")
    await press(env, UID, "acc:fg")
    today = env.ctx.clock.today()
    await write_day(env.access, today)
    row = await daily_row(env, today)
    assert (row["joined"], row["gone"], row["people"]) == (1, 1, 0)


async def test_reading_the_rows_applies_the_floor_again(env):  # noqa: F811
    daily = PeopleDaily(env.access.repo.db)  # a row written before a floor change, or backfilled by hand
    await daily.write({"day": "2026-10-01", "people": 2, "joined": 0, "gone": 0, "queued": 0,
                       "consent_replies": None, **dict.fromkeys(GATED, 7)})
    await daily.write({"day": "2026-10-02", "people": 5, "joined": 0, "gone": 0, "queued": 0,
                       "consent_replies": None, **dict.fromkeys(GATED, 7), "active": 2})
    first, second = await daily.rows()
    assert all(first[name] is None for name in GATED)
    assert all(second[name] is None for name in GATED), "two active people are two people"


async def test_forget_leaves_the_daily_rows_and_counts_as_gone(env):  # noqa: F811
    await three_in(env)
    today = env.ctx.clock.today()
    await write_day(env.access, today - timedelta(days=1))
    before = await daily_row(env, today - timedelta(days=1))

    await say(env, UID, "/forget")
    await press(env, UID, "acc:fg")
    assert env.ctx.tenants.get(UID) is None

    assert await daily_row(env, today - timedelta(days=1)) == before
    await write_day(env.access, today)
    assert (await daily_row(env, today))["gone"] == 1


async def test_the_daily_job_writes_yesterday_and_keeps_today_s_events(env):  # noqa: F811
    await three_in(env)  # three «Согласен» today: today's row counts them as they happen
    await env.access.daily()
    await env.access.daily()  # a second run the same day replaces yesterday's row, never adds one
    rows = await PeopleDaily(env.access.repo.db).rows()
    today = env.ctx.clock.today()
    assert [r["day"] for r in rows] == [(today - timedelta(days=1)).isoformat(), today.isoformat()]
    assert (rows[0]["people"], rows[1]["joined"]) == (0, 3)
    await write_day(env.access, today)  # the job tomorrow: today's events stay
    assert (await daily_row(env, today))["joined"] == 3


def test_the_floor_is_three():
    assert FLOOR == 3
