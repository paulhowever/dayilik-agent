"""The reverse flow: closed days, weeks and months as markdown in data/vault_out, which the owner's Mac pulls
into his vault's raw/planner.

Only what the code already counts for the evening, the week and the month: plan lines and numbers, never a
model's retelling. Never: docs and the other ignored topics, football, markets, the groupmates' chat. A period is
written once it is closed (a day at 04:00 the next morning) and re-rendered for RECHECK_DAYS after: a file is
rewritten, with a new `updated`, only when its text changed (an /undo of yesterday, a late day score), so the
vault's /ingest sees a new version of the same source.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from planner.features.proactive.monthly import TOPIC_NAMES, gather, month_of
from planner.features.proactive.weekly import week_stats
from planner.models import Item, ItemStatus, ItemType
from planner.services.agenda import active_between, day_start, trainings_done
from planner.services.dedupe import unique
from planner.text.dates import MONTH_NAMES, MONTH_OF, WEEKDAY_NAMES
from planner.text.ru import clip, fmt_decimal
from planner.topics import IGNORED_ROLES, NO_LLM_ROLES, NON_PLAN_TOPICS

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

RECHECK_DAYS = 7
CLOSES_AT = timedelta(hours=4)  # a day is closed at 04:00 the next morning: the late mood answer is in by then
HIDDEN = NO_LLM_ROLES | IGNORED_ROLES | NON_PLAN_TOPICS
NOTE_TOPICS = ("it", "work", "me")
NOTE_CHARS = 300
TITLE_CHARS = 120  # a plan line, not a pasted letter: a long item (a whole cover letter) is cut


def _shown(item: Item | None) -> bool:
    return item is not None and item.topic not in HIDDEN


def _line(item: Item) -> str:
    title = clip(item.title, TITLE_CHARS, squash=True)
    return f"{title} ({item.topic})" if item.topic else title


def _section(title: str, rows: list[str]) -> list[str]:
    return [f"## {title}", *rows, ""] if rows else []


async def _events_on(ctx: AppContext, start: datetime, end: datetime) -> dict[str, list[tuple[Item, date | None]]]:
    """(item, the date it was moved to) per plan-event kind in [start, end), each item once (its last event),
    the hidden topics left out. The date comes from the event (planned_for + days), not from the item now."""
    rows = await ctx.db.fetchall(
        "SELECT kind, item_id, planned_for, meta FROM plan_events WHERE ts >= ? AND ts < ? ORDER BY ts",
        (start.isoformat(), end.isoformat()))
    found: dict[str, dict[int, tuple[Item, date | None]]] = {}
    for r in rows:
        if r["item_id"] is None:
            continue
        item = await ctx.items.get(int(r["item_id"]))
        if item is None or not _shown(item):
            continue
        moved = None
        try:
            days = int(json.loads(r["meta"] or "{}").get("days") or 0)
            if r["planned_for"] and days:
                moved = date.fromisoformat(r["planned_for"]) + timedelta(days=days)
        except (ValueError, TypeError, AttributeError):
            pass
        found.setdefault(str(r["kind"]), {})[item.id or 0] = (item, moved)
    return {k: list(v.values()) for k, v in found.items()}


def _event_line(ctx: AppContext, item: Item) -> str:
    title = clip(item.title, TITLE_CHARS, squash=True)
    if item.all_day or item.start_at is None:
        return f"- {title}"
    return f"- {ctx.clock.local(item.start_at):%H:%M} {title}"


async def day_text(ctx: AppContext, day: date) -> str | None:
    """The day's markdown body, or None when nothing happened in it."""
    start, end = day_start(ctx, day), day_start(ctx, day + timedelta(days=1))
    by_kind = await _events_on(ctx, start, end)
    done = [i for i, _ in by_kind.get("day_closed", []) if i.status == ItemStatus.DONE]
    rolled = [f"{_line(i)} → {moved:%d.%m}" if moved else _line(i) for i, moved in by_kind.get("rolled_over", [])]
    dropped = [i for i, _ in by_kind.get("dropped", []) if i.status == ItemStatus.DROPPED]
    events = unique(ctx, [i for _, i in await active_between(ctx, day, day + timedelta(days=1),
                                                             types=(ItemType.EVENT,)) if _shown(i)], one_day=True)
    trainings = await trainings_done(ctx, day, day + timedelta(days=1))
    score = await ctx.db.fetchval("SELECT score FROM day_scores WHERE day = ?", (day.isoformat(),))
    marks = ", ".join("?" for _ in NOTE_TOPICS)
    notes = await ctx.db.fetchall(  # the planner chat only: the groupmates' chat never goes to the vault
        f"SELECT topic, text FROM messages WHERE chat_id = ? AND topic IN ({marks}) AND text IS NOT NULL"
        " AND text != '' AND date >= ? AND date < ? ORDER BY date",
        (ctx.owner.chat_id, *NOTE_TOPICS, start.isoformat(), end.isoformat()))
    body = [
        *_section("Сделано", [f"- {_line(i)}" for i in done]),
        *_section("Перенесено", [f"- {r}" for r in rolled]),
        *_section("Снято", [f"- {_line(i)}" for i in dropped]),
        *_section("События", [_event_line(ctx, i) for i in events]),
        *_section("Тренировка", ["была"] if trainings else []),
        *_section("Оценка дня", [f"{score}/5"] if score is not None else []),
        *_section("Заметки", [f"- [{n['topic']}] {clip(str(n['text']), NOTE_CHARS, squash=True)}" for n in notes]),
    ]
    if not body:
        return None
    return "\n".join([f"# {day.day} {MONTH_OF[day.month - 1]} {day.year}, {WEEKDAY_NAMES[day.weekday()]}", "", *body])


async def week_text(ctx: AppContext, monday: date) -> str | None:
    sunday = monday + timedelta(days=6)
    stats = await week_stats(ctx, sunday)
    if stats.empty and stats.mood is None:
        return None
    done, rolled = [i for i in stats.done if _shown(i)], [i for i in stats.rolled if _shown(i)]
    dropped = [i for i in stats.dropped if _shown(i)]  # counted like the lists: hidden topics are not even a number
    lines = [f"# Неделя {monday:%d.%m} – {sunday:%d.%m.%Y}", "",
             f"Сделано: {len(done)} · перенесено: {len(rolled)} · снято: {len(dropped)}"]
    if stats.trainings:
        lines.append(f"Тренировок: {stats.trainings}")
    if stats.classes:
        lines.append(f"Пар: {stats.classes}")
    if stats.routines_planned:
        lines.append(f"Рутины: {stats.routines_done} из {stats.routines_planned}")
    if stats.stages:
        lines.append(f"Стадий учёбы пройдено: {stats.stages}")
    if stats.mood is not None:
        lines.append(f"Средняя оценка дня: {fmt_decimal(str(stats.mood))}")
    lines.append("")
    lines += _section("Сделано", [f"- {_line(i)}" for i in done])
    lines += _section("Перенесено", [f"- {_line(i)}" for i in rolled])
    return "\n".join(lines)


async def month_text(ctx: AppContext, first: date) -> str | None:
    m = await gather(ctx, first)
    known = [s for s in m.mood if s]
    if not m.closed and not sum(m.trainings) and not known:
        return None
    lines = [f"# {MONTH_NAMES[first.month - 1]} {first.year}", "", f"Закрыто: {m.closed}"]
    if m.dated:
        lines.append(f"В срок: {m.on_time} из {m.dated}" + (f" · снято: {m.dropped}" if m.dropped else ""))
    if m.tracked_from:
        lines.append(f"Бот считает с {m.tracked_from:%d.%m}")
    if m.best_day:
        lines.append(f"Лучший день: {m.best_day:02d}.{first.month:02d} ({m.done[m.best_day - 1]} закрыто)")
    if m.streak >= 2:
        lines.append(f"Лучшая серия: {m.streak} дн. подряд")
    if sum(m.trainings):
        lines.append(f"Тренировок: {sum(m.trainings)}")
    if m.closed_by_topic:
        lines.append("По темам: " + " · ".join(f"{TOPIC_NAMES.get(t, t)} {n}" for t, n in
                                                sorted(m.closed_by_topic.items(), key=lambda p: -p[1])))
    if known:
        avg = fmt_decimal(f"{sum(known) / len(known):.1f}")
        lines.append(f"Оценка дня: {avg} в среднем ({len(known)} ответов)")
    if m.carried:
        lines.append(f"Переходит дальше: {m.carried}")
    return "\n".join(lines) + "\n"  # the portfolio series stays out: markets never go to the vault


def _write(path: Path, key: str, value: str, body: str, stamp: str) -> bool:
    """Write the file when its body changed; the frontmatter's `updated` is the time of this version."""
    try:
        if path.read_text(encoding="utf-8").split("\n---\n", 1)[-1] == body:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nsource: dayilik\n{key}: {value}\nupdated: {stamp}\n---\n{body}", encoding="utf-8")
    return True


async def export(ctx: AppContext) -> list[str]:
    """Write the closed periods of the last RECHECK_DAYS whose text changed. Returns the written paths."""
    if not await ctx.kv.get("vault_out"):
        return []
    root = ctx.layout.vault_out
    now = ctx.clock.now()
    stamp = f"{now:%Y-%m-%dT%H:%M}"
    last = (now - CLOSES_AT).date() - timedelta(days=1)  # the last closed day
    periods: list[tuple[str, str, str, str | None]] = []
    for back in range(RECHECK_DAYS):
        day = last - timedelta(days=back)
        periods.append((f"day/{day.isoformat()}.md", "date", day.isoformat(), await day_text(ctx, day)))
    monday = last - timedelta(days=last.weekday() + (0 if last.weekday() == 6 else 7))  # the last closed week
    year, week, _ = monday.isocalendar()
    periods.append((f"week/{year}-W{week:02d}.md", "week", f"{year}-W{week:02d}", await week_text(ctx, monday)))
    following = last + timedelta(days=1)
    if (following - month_of(following, previous=False)).days < RECHECK_DAYS:  # a month closed lately
        first = month_of(following, previous=True)
        periods.append((f"month/{first:%Y-%m}.md", "month", f"{first:%Y-%m}", await month_text(ctx, first)))
    written = [rel for rel, key, value, body in periods if body and _write(root / rel, key, value, body, stamp)]
    from planner.features.proactive.vault_memory import memory_files  # the facts, themed

    files = await memory_files(ctx)
    for old in sorted((root / "memory").glob("*.md")):  # a theme (or the index) no longer made: blank, never delete
        files.setdefault(old.name, "")  # (the Mac pulls without --delete, so a gone file would stay in the vault)
    for name, body in files.items():
        if _write(root / "memory" / name, "memory", name.removesuffix(".md"), body, stamp):
            written.append(f"memory/{name}")
    if written:
        log.info("vault_out: %d files (%d of memory)", len(written), sum(w.startswith("memory/") for w in written))
    return written
