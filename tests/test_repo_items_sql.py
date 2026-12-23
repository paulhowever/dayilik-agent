"""ItemsRepo read methods moved out of features and services: each gives what the SQL it replaced gave."""

import sqlite3
from datetime import date

from planner.repo.items import export_rows
from tests.fakes import make_env
from tests.support.plan_rows import add_event, add_item, at


async def _seed(ctx):
    mon = date(2026, 10, 12)
    a = await add_item(ctx, topic="itmo", start=at(2026, 10, 12, 9))
    b = await add_item(ctx, topic="itmo", start=at(2026, 10, 12, 10), status="done")
    c = await add_item(ctx, topic="gym", type="event", start=at(2026, 10, 12, 18))
    d = await add_item(ctx, topic="gym", type="task", start=at(2026, 10, 13, 18), status="dropped")
    n = await add_item(ctx, topic="it", type="note", start=at(2026, 10, 12, 11))
    for i in range(3):
        await add_event(ctx, "rolled_over", a, at(2026, 10, 12, 20 + i % 2), mon)
    await add_event(ctx, "day_closed", c, at(2026, 10, 12, 21), mon)
    await add_event(ctx, "dropped", d, at(2026, 10, 12, 22), mon)  # not in the item list, but planned that day
    await add_event(ctx, "day_closed", None, at(2026, 10, 12, 22), mon)
    return a, b, c, d, n


async def test_day_plan_count_equals_union_sql(db, clock):
    ctx = (await make_env(db, clock)).ctx
    await _seed(ctx)
    old = await ctx.db.fetchall(
        "SELECT item_id FROM plan_events WHERE planned_for = ? AND item_id IS NOT NULL"
        " AND kind IN ('day_closed', 'rolled_over', 'dropped')"
        " UNION SELECT id FROM items WHERE status IN ('active', 'done') AND type != 'note'"
        " AND substr(start_at, 1, 10) = ?", ("2026-10-12", "2026-10-12"))
    assert await ctx.items.day_plan_count("2026-10-12") == len(old) == 4  # a, b, c (items) and d (event)
    assert await ctx.items.day_plan_count("2026-10-20") == 0


async def test_rolled_over_topics_threshold_and_order(db, clock):
    ctx = (await make_env(db, clock)).ctx
    a, _b, c, *_ = await _seed(ctx)
    for _ in range(5):
        await add_event(ctx, "rolled_over", c, at(2026, 10, 13, 8))
    since = at(2026, 10, 12, 0).isoformat()
    assert await ctx.items.rolled_over_topics(since) == [("gym", 5), ("itmo", 3)]  # most rolled first
    assert await ctx.items.rolled_over_topics(since, at_least=6) == []
    assert await ctx.items.rolled_over_topics(at(2026, 10, 13, 0).isoformat()) == [("gym", 5)]
    assert a


async def test_gym_planned_count_window_and_status(db, clock):
    ctx = (await make_env(db, clock)).ctx
    await _seed(ctx)
    await add_item(ctx, topic="gym", type="deadline", start=at(2026, 10, 12, 19))  # not an event or a task
    lo, hi = at(2026, 10, 12, 0).isoformat(), at(2026, 10, 13, 0).isoformat()
    assert await ctx.items.gym_planned_count(lo, hi) == 1  # the dropped one and the deadline are out
    assert await ctx.items.gym_planned_count(hi, at(2026, 10, 14, 0).isoformat()) == 0


async def test_event_rows_and_live_rows_equal_their_sql(db, clock):
    ctx = (await make_env(db, clock)).ctx
    await _seed(ctx)
    s, e = at(2026, 10, 12, 0).isoformat(), at(2026, 10, 14, 0).isoformat()
    old_ev = await ctx.db.fetchall(
        "SELECT e.ts, e.kind, e.item_id, e.planned_for, i.topic, i.start_at AS item_start"
        " FROM plan_events e LEFT JOIN items i ON i.id = e.item_id WHERE e.ts >= ? AND e.ts < ? ORDER BY e.ts",
        (s, e))
    old_it = await ctx.db.fetchall(
        "SELECT id, type, topic, start_at, end_at, all_day FROM items"
        " WHERE status IN ('active', 'done') AND start_at >= ? AND start_at < ?", (s, e))
    new_ev, new_it = await ctx.items.event_rows(s, e), await ctx.items.live_rows(s, e)
    assert [tuple(r) for r in new_ev] == [tuple(r) for r in old_ev] and len(new_ev) == 6
    assert [tuple(r) for r in new_it] == [tuple(r) for r in old_it] and len(new_it) == 4  # dropped is out
    assert [r["kind"] for r in new_ev][:1] == ["rolled_over"] and new_ev[-1]["item_id"] is None  # LEFT JOIN


async def test_recent_note_rows_order_filter_limit(db, clock):
    ctx = (await make_env(db, clock)).ctx
    await _seed(ctx)
    await add_item(ctx, topic="work", type="note", start=None)
    await add_item(ctx, topic="work", type="note", start=None, status="dropped")
    rows = await ctx.items.recent_note_rows("2000-01-01", 10)
    assert len(rows) == 2 and all(r["topic"] is None for r in rows)
    assert rows[0]["date"] >= rows[1]["date"]  # newest first
    assert len(await ctx.items.recent_note_rows("2000-01-01", 1)) == 1
    assert await ctx.items.recent_note_rows("2999-01-01", 10) == []


async def test_export_rows_dated_first_no_dropped(db, clock, tmp_path):
    ctx = (await make_env(db, clock)).ctx
    await _seed(ctx)
    await add_item(ctx, topic="me", start=None)
    path = tmp_path / "copy.db"
    await ctx.db.execute("VACUUM INTO ?", (str(path),))
    con = sqlite3.connect(path)
    try:
        rows = export_rows(con)
        old = con.execute("SELECT title, topic, start_at, all_day, status FROM items WHERE status != 'dropped' "
                          "ORDER BY start_at IS NULL, start_at, id").fetchall()
    finally:
        con.close()
    assert rows == old and len(rows) == 5 and rows[-1][2] is None  # undated last
