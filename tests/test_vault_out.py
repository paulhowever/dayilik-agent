"""The reverse flow: the bot writes closed days, weeks and months to data/vault_out as plain markdown (the
numbers and plan lines the code already counts, never a model's retelling), the owner's machine pulls them into the
vault's raw/planner."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.features.proactive import vault_out
from planner.models import Item, ItemStatus, ItemType
from tests.fakes import CHAT, make_env

MSK = ZoneInfo("Europe/Moscow")


def at(day, hour=12, month=10):
    return datetime(2026, month, day, hour, 0, tzinfo=MSK)


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.tmp = tmp_path
    return e


async def add(env, title, *, topic="itmo", status=ItemStatus.DONE, kind=ItemType.TASK, start=None, all_day=True):
    return await env.ctx.items.insert(Item(type=kind, title=title, topic=topic, status=status,
                                           start_at=start or at(15), all_day=all_day))


async def event(env, kind, item_id, when):
    await env.ctx.db.execute("INSERT INTO plan_events (ts, kind, item_id) VALUES (?, ?, ?)",
                             (when.isoformat(), kind, item_id))


async def note(env, text, when, topic="it", chat=CHAT):
    msg_id = int(when.timestamp())
    await env.ctx.db.execute("INSERT INTO messages (chat_id, msg_id, topic, date, kind, text) VALUES (?, ?, ?, ?,"
                             " 'text', ?)", (chat, msg_id, topic, when.isoformat(), text))


def out(env):
    return env.tmp / "vault_out"


async def seed_thursday(env):
    lab = await add(env, "Сдать лабу 3 по МО")
    await event(env, "day_closed", lab.id, at(15, 19))
    stat = await add(env, "ДЗ по стату", status=ItemStatus.ACTIVE, start=at(20))  # moved again since
    await env.ctx.db.execute("INSERT INTO plan_events (ts, kind, item_id, planned_for, meta) VALUES (?, 'rolled_over',"
                             " ?, '2026-10-15', '{\"days\": 2}')", (at(15, 22).isoformat(), stat.id))
    old = await add(env, "Старое дело", status=ItemStatus.DROPPED)
    await event(env, "dropped", old.id, at(15, 22))
    secret = await add(env, "Договор", topic="docs")
    await event(env, "day_closed", secret.id, at(15, 20))
    await add(env, "Пара по МО", kind=ItemType.EVENT, status=ItemStatus.ACTIVE, start=at(15, 10), all_day=False)
    await add(env, "Арсенал — Спартак", topic="sport", kind=ItemType.EVENT, status=ItemStatus.ACTIVE,
              start=at(15, 19), all_day=False)
    await env.ctx.db.execute("INSERT INTO day_scores (day, score, ts) VALUES ('2026-10-15', 4, ?)",
                             (at(15, 22).isoformat(),))
    await note(env, "идея: бот для зала", at(15, 13))
    await note(env, "одногруппники: дз до пятницы", at(15, 14), topic="itmo", chat=-100555)


async def test_a_closed_day_is_written_with_what_the_code_counted(env):
    await seed_thursday(env)
    written = await vault_out.export(env.ctx)
    assert "day/2026-10-15.md" in written
    text = (out(env) / "day/2026-10-15.md").read_text(encoding="utf-8")
    assert text.startswith("---\nsource: dayilik\ndate: 2026-10-15\nupdated: 2026-10-16T12:00\n---\n")
    assert "# 15 октября 2026, четверг" in text
    assert "## Сделано\n- Сдать лабу 3 по МО (itmo)\n" in text
    assert "## Перенесено\n- ДЗ по стату (itmo) → 17.10\n" in text  # the date of that day's move, not today's
    assert "## Снято\n- Старое дело (itmo)\n" in text
    assert "## События\n- 10:00 Пара по МО\n" in text
    assert "## Оценка дня\n4/5\n" in text
    assert "## Заметки\n- [it] идея: бот для зала\n" in text
    assert "Договор" not in text and "Арсенал" not in text and "одногруппники" not in text


async def test_today_and_empty_days_are_not_written(env):
    await seed_thursday(env)
    lab = await add(env, "Сегодняшнее", start=at(16))
    await event(env, "day_closed", lab.id, at(16, 9))
    written = await vault_out.export(env.ctx)
    assert not any(p.startswith(("day/2026-10-16", "day/2026-10-14")) for p in written)


async def test_a_day_closes_at_four_in_the_morning(db, tmp_path):
    from planner.clock import FixedClock

    env = await make_env(db, FixedClock(at(16, 3)), data_dir=str(tmp_path))
    env.tmp = tmp_path
    await seed_thursday(env)
    assert "day/2026-10-15.md" not in await vault_out.export(env.ctx)
    env.clock.set(at(16, 4))
    assert "day/2026-10-15.md" in await vault_out.export(env.ctx)


async def test_a_file_is_rewritten_only_when_its_content_changed(env):
    await seed_thursday(env)
    await vault_out.export(env.ctx)
    env.clock.set(at(16, 13))
    assert await vault_out.export(env.ctx) == []
    await env.ctx.db.execute("UPDATE day_scores SET score = 5 WHERE day = '2026-10-15'")  # changed afterwards
    assert await vault_out.export(env.ctx) == ["day/2026-10-15.md"]
    text = (out(env) / "day/2026-10-15.md").read_text(encoding="utf-8")
    assert "updated: 2026-10-16T13:00" in text and "5/5" in text


async def test_old_days_are_left_as_written(env):
    lab = await add(env, "Давнее", start=at(5))
    await event(env, "day_closed", lab.id, at(5, 19))
    assert "day/2026-10-05.md" not in await vault_out.export(env.ctx)  # more than 7 days back


async def test_the_closed_week_counts_only_its_own_days(env):
    lab = await add(env, "Лаба 2 по стату", start=at(8))
    await event(env, "day_closed", lab.id, at(8, 19))
    hidden = await add(env, "Справка в МФЦ", topic="docs", start=at(8))
    await event(env, "day_closed", hidden.id, at(8, 20))
    later = await add(env, "Уже на этой неделе", start=at(13))
    await event(env, "day_closed", later.id, at(13, 19))
    await env.ctx.db.execute("INSERT INTO day_scores (day, score, ts) VALUES ('2026-10-09', 3, ?)",
                             (at(9, 22).isoformat(),))
    written = await vault_out.export(env.ctx)
    assert "week/2026-W41.md" in written and not any(p.startswith("week/2026-W42") for p in written)
    text = (out(env) / "week/2026-W41.md").read_text(encoding="utf-8")
    assert text.startswith("---\nsource: dayilik\nweek: 2026-W41\nupdated: 2026-10-16T12:00\n---\n")
    assert "Сделано: 1 · перенесено: 0 · снято: 0" in text
    assert "- Лаба 2 по стату (itmo)" in text and "Уже на этой неделе" not in text
    assert "Средняя оценка дня: 3" in text


async def test_the_closed_month_is_written_without_markets(db, tmp_path):
    from planner.clock import FixedClock

    env = await make_env(db, FixedClock(at(2, 12, month=11)), data_dir=str(tmp_path))
    env.tmp = tmp_path
    for day in (14, 15):
        lab = await add(env, f"Лаба {day}", start=at(day))
        await event(env, "day_closed", lab.id, at(day, 19))
    written = await vault_out.export(env.ctx)
    assert "month/2026-10.md" in written
    text = (out(env) / "month/2026-10.md").read_text(encoding="utf-8")
    assert text.startswith("---\nsource: dayilik\nmonth: 2026-10\nupdated: 2026-11-02T12:00\n---\n# Октябрь 2026")
    assert "Закрыто: 2" in text
    assert "IMOEX" not in text and "Биткоин" not in text


async def test_off_writes_nothing(env):
    await seed_thursday(env)
    await env.ctx.kv.set("vault_out", False)
    assert await vault_out.export(env.ctx) == []
    assert not out(env).exists()


def test_the_job_runs_hourly_and_after_a_start():
    from planner.features.proactive.feature import ProactiveFeature

    job = next(j for j in ProactiveFeature().jobs() if j.id == "proactive.vault_out")
    assert job.interval_seconds == 3600 and job.after_start is not None


async def test_a_long_title_is_clipped(env):
    letter = "Поливать фикус раз в неделю. " + "Летом чаще, зимой реже. " * 12
    long = await add(env, letter, topic="it")
    await event(env, "day_closed", long.id, at(15, 19))
    await vault_out.export(env.ctx)
    text = (out(env) / "day/2026-10-15.md").read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if ln.startswith("- Поливать"))
    assert len(line) <= vault_out.TITLE_CHARS + len("- … (it)") and line.endswith("… (it)")
