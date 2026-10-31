"""Monthly digest (the 1st, 12:00, «бот» topic): one picture and a short caption about the month just ended.

Positive but factual, the way good «month in review» screens are: one headline number, the best day, a single
highlight, comparisons only against himself and only when they flatter honestly (a worse month is told by its
absolute numbers and what carries over, never with a down arrow). A month with nothing in it sends nothing;
the first month has no comparison and says it is the starting point. No model call, no tokens.
"""

from __future__ import annotations

import asyncio
import calendar
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from html import escape
from typing import TYPE_CHECKING

from planner.features.proactive.common import SUMMARY, Target, active_between, day_start
from planner.models import Item, ItemStatus, ItemType
from planner.services.dedupe import unique

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

MONTHS = ("Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь",
          "Декабрь")
MONTHS_IN = ("январе", "феврале", "марте", "апреле", "мае", "июне", "июле", "августе", "сентябре", "октябре",
             "ноябре", "декабре")
MONTHS_TO = ("…", "…", "…", "…", "май", "…", "…", "…", "…", "…", "…",
             "…")
TOPIC_NAMES = {"itmo": "ИТМО", "summary": "план", "work": "работа"}
NOT_PLAN = ("gym", "sport")
PLAN_TOPICS = ("summary", "itmo", "work", "general", None)  # notes (me/it) and docs never count or show
CAPTION_LIMIT = 1024


@dataclass
class Month:
    first: date
    days: int
    done: list[int]
    total: list[int]
    closed_by_topic: dict[str, int] = field(default_factory=dict)
    carried: int = 0
    trainings: list[int] = field(default_factory=list)
    week_labels: list[str] = field(default_factory=list)
    tracked_from: date | None = None  # the bot started counting mid-month
    mood: list[int | None] = field(default_factory=list)
    series_name: str = ""
    series: list[float] = field(default_factory=list)
    prev_done: int | None = None  # closed in the month before, None when the bot did not run then

    @property
    def closed(self) -> int:
        return sum(self.done)

    @property
    def planned(self) -> int:
        return sum(self.total)

    @property
    def best_day(self) -> int | None:
        best = max(range(self.days), key=lambda i: (self.done[i], -self.total[i]), default=None)
        return best + 1 if best is not None and self.done[best] >= 2 else None

    @property
    def streak(self) -> int:
        best = run = 0
        for done, total in zip(self.done, self.total):
            if total == 0:
                continue
            run = run + 1 if done else 0
            best = max(best, run)
        return best


def month_of(day: date, *, previous: bool) -> date:
    first = day.replace(day=1)
    return (first - timedelta(days=1)).replace(day=1) if previous else first


def _counted(item: Item | None) -> bool:
    return item is not None and item.topic in PLAN_TOPICS and not item.meta.get("rrule")


async def _closed_by_day(ctx: AppContext, first: date, end: date) -> tuple[dict[int, int], dict[str, int]]:
    """Plan lines closed in [first, end), by day of the month and by topic (each item once)."""
    seen: dict[int, date] = {}
    for e in await ctx.plan_events.since(day_start(ctx, first)):
        if e["kind"] == "day_closed" and e["item_id"] is not None:
            when = ctx.clock.local(datetime.fromisoformat(e["ts"])).date()
            if when < end:
                seen.setdefault(e["item_id"], when)
    by_day: dict[int, int] = {}
    by_topic: dict[str, int] = {}
    for item_id, when in seen.items():
        item = await ctx.items.get(item_id)
        if item is None or not _counted(item) or item.status != ItemStatus.DONE:  # reopened since: it is open
            continue
        topic = item.topic or "summary"
        by_day[when.day] = by_day.get(when.day, 0) + 1
        by_topic[topic] = by_topic.get(topic, 0) + 1
    return by_day, by_topic


async def _trainings(ctx: AppContext, first: date, end: date, today: date) -> tuple[list[int], list[str]]:
    weeks: list[int] = []
    labels: list[str] = []
    monday = first - timedelta(days=first.weekday())
    while monday < end:
        lo, hi = max(monday, first), min(monday + timedelta(days=7), end, today + timedelta(days=1))
        count = 0
        if lo < hi:
            by_day: dict[date, list[Item]] = {}
            for day, item in await active_between(ctx, lo, hi, types=(ItemType.EVENT,)):
                if item.topic == "gym":
                    by_day.setdefault(day, []).append(item)
            count = sum(len(unique(ctx, items, one_day=True)) for items in by_day.values())
            marked = await ctx.db.fetchval(
                "SELECT COUNT(*) FROM plan_events WHERE kind = 'training_done' AND ts >= ? AND ts < ?",
                (day_start(ctx, lo).isoformat(), day_start(ctx, hi).isoformat()))
            count = max(count, int(marked or 0))
        weeks.append(count)
        labels.append(f"{max(monday, first):%d.%m}")
        monday += timedelta(days=7)
    return weeks, labels


async def _series(ctx: AppContext, first: date, end: date) -> tuple[str, list[float]]:
    try:
        positions = await ctx.db.fetchall("SELECT key, qty FROM portfolio_positions WHERE key LIKE 'share:%'")
    except Exception:  # noqa: BLE001 - markets feature off: no table
        positions = []
    qty = {r["key"]: float(r["qty"]) for r in positions} or {"index:IMOEX": 1.0}
    marks = ", ".join("?" for _ in qty)
    try:
        rows = await ctx.db.fetchall(
            f"SELECT key, day, price FROM market_history WHERE key IN ({marks}) AND day >= ? AND day < ? ORDER BY day",
            (*qty, first.isoformat(), end.isoformat()))
    except Exception:  # noqa: BLE001
        return "", []
    by_day: dict[str, dict[str, float]] = {}
    for r in rows:
        by_day.setdefault(r["day"], {})[r["key"]] = float(r["price"])
    values: list[float] = []
    last: dict[str, float] = {}
    for day in sorted(by_day):
        last.update(by_day[day])
        if len(last) == len(qty):
            values.append(sum(qty[k] * last[k] for k in qty))
    if len(values) < 2 or not values[0]:
        return "", []
    return ("…" if positions else "IMOEX"), [(v / values[0] - 1) * 100 for v in values]


async def gather(ctx: AppContext, first: date) -> Month:
    days = calendar.monthrange(first.year, first.month)[1]
    end = first + timedelta(days=days)
    today = ctx.clock.today()
    by_day, by_topic = await _closed_by_day(ctx, first, end)
    done = [by_day.get(d, 0) for d in range(1, days + 1)]
    still_open = [(d, i) for d, i in await active_between(ctx, first, min(end, today), recurring=False,
                                                          types=(ItemType.TASK, ItemType.DEADLINE))
                  if i.topic in PLAN_TOPICS]
    open_by_day: dict[int, int] = {}
    for d, _ in still_open:
        open_by_day[d.day] = open_by_day.get(d.day, 0) + 1
    total = [done[d - 1] + open_by_day.get(d, 0) for d in range(1, days + 1)]
    month = Month(first, days, done, total, by_topic, carried=len(still_open))
    month.trainings, month.week_labels = await _trainings(ctx, first, end, today)
    started = await ctx.db.fetchval("SELECT MIN(ts) FROM plan_events")
    if started:
        began = ctx.clock.local(datetime.fromisoformat(started)).date()
        if first < began < end:  # weeks before the bot counted anything are not «zero trainings»
            month.tracked_from = began
            keep = [i for i, label in enumerate(month.week_labels)
                    if first + timedelta(days=7 * i - first.weekday() + 6) >= began]
            month.trainings = [month.trainings[i] for i in keep]
            month.week_labels = [month.week_labels[i] for i in keep]
    scores = {r["day"]: int(r["score"]) for r in await ctx.db.fetchall(
        "SELECT day, score FROM day_scores WHERE day >= ? AND day < ?", (first.isoformat(), end.isoformat()))}
    month.mood = [scores.get((first + timedelta(days=i)).isoformat()) for i in range(days)]
    month.series_name, month.series = await _series(ctx, first, end)
    prev_first = month_of(first, previous=True)
    if started and started < day_start(ctx, prev_first + timedelta(days=20)).isoformat():
        prev_by_day, _ = await _closed_by_day(ctx, prev_first, first)
        month.prev_done = sum(prev_by_day.values())
    return month


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many


def highlight(m: Month) -> str:
    """One finding, by priority: beat the last month, a streak, the best week, else «starting point»."""
    if m.prev_done is not None and m.closed > m.prev_done:
        return f"закрыл больше, чем в {MONTHS_IN[m.first.month - 2]}: {m.closed} против {m.prev_done}"
    if m.streak >= 3:
        return f"{m.streak} {_plural(m.streak, 'день', 'дня', 'дней')} подряд с закрытыми пунктами"
    weeks = [sum(m.done[i:i + 7]) for i in range(0, m.days, 7)]
    if weeks and max(weeks) >= 3:
        w = weeks.index(max(weeks))
        lo = m.first + timedelta(days=7 * w)
        hi = min(lo + timedelta(days=6), m.first + timedelta(days=m.days - 1))
        return f"лучшая неделя — {lo:%d.%m}–{hi:%d.%m}: {max(weeks)} закрыто"
    return "это точка отсчёта: со следующего месяца будет с чем сравнить"


def caption(m: Month) -> str:
    idx = m.first.month - 1
    head = f"Закрыто <b>{m.closed}</b> {_plural(m.closed, 'пункт', 'пункта', 'пунктов')}"
    pct = round(100 * m.closed / m.planned) if m.planned else None
    if pct is not None and pct >= 50:  # a weak share is not shown: the absolute number speaks for itself
        head += f" из {m.planned} ({pct}%)"
    if m.best_day:
        head += f". Лучший день — <b>{m.best_day:02d}.{m.first.month:02d}</b>: {m.done[m.best_day - 1]} закрыто"
    since = f" <i>(бот считает с {m.tracked_from:%d.%m})</i>" if m.tracked_from else ""
    lines = [f"🗓 <b>{MONTHS[idx]} в цифрах</b>{since}", head + "."]
    if sum(m.trainings):
        lines.append(f"Тренировок: <b>{sum(m.trainings)}</b> 💪")
    lines.append(f"<b>Главное:</b> {escape(highlight(m))} ✨")
    details = []
    if m.closed_by_topic:
        details.append(" · ".join(f"{TOPIC_NAMES.get(t, t)} {n}"
                                  for t, n in sorted(m.closed_by_topic.items(), key=lambda p: -p[1])))
    if m.streak >= 2:
        details.append(f"Лучшая серия: {m.streak} {_plural(m.streak, 'день', 'дня', 'дней')} подряд")
    known = [s for s in m.mood if s]
    if known:
        avg = f"{sum(known) / len(known):.1f}".replace(".", ",")
        details.append(f"Оценка дня: {avg} в среднем ({len(known)} "
                       f"{_plural(len(known), 'ответ', 'ответа', 'ответов')})")
    if m.series:
        details.append(f"{m.series_name}: {m.series[-1]:+.1f}% за месяц".replace(".", ",").replace("-", "−"))
    if m.carried:
        details.append(f"В {MONTHS_TO[(idx + 1) % 12]} переходит: {m.carried}")
    text = "\n".join(lines)
    if details:
        text += "\n<blockquote expandable>" + "\n".join(details) + "</blockquote>"
    return text if len(text) <= CAPTION_LIMIT else "\n".join(lines)[:CAPTION_LIMIT]


async def build_monthly(ctx: AppContext, first: date) -> tuple[bytes, str] | None:
    from planner.features.proactive.monthly_chart import ChartData, render

    m = await gather(ctx, first)
    if m.closed == 0 and sum(m.trainings) == 0:
        return None
    tiles = [(str(m.closed), "закрыто пунктов")]
    if m.planned:
        tiles.append((f"{round(100 * m.closed / m.planned)}%", "…"))
    tiles.append((str(sum(m.trainings)), "тренировок"))
    data = ChartData(first.year, first.month, f"{MONTHS[first.month - 1]} {first.year}", tiles, m.done, m.total,
                     m.best_day, m.trainings, len(await ctx.kv.get("gym_days") or []) or None, m.mood,
                     m.series_name, m.series, m.week_labels)
    picture = await asyncio.to_thread(render, data)
    return picture, caption(m)


async def run_monthly(ctx: AppContext, target: Target | None = None, *, previous: bool = True) -> int | None:
    """Scheduled run: only on the 1st, about the month just ended. On demand (/month) any month."""
    today = ctx.clock.today()
    if target is None and today.day != 1:
        return None
    built = await build_monthly(ctx, month_of(today, previous=previous))
    if built is None:
        if target is not None:
            return await ctx.tg.send("За этот месяц пока нечего показать.", thread_id=target.thread_id,
                                     reply_to=target.reply_to, chat_id=target.chat_id)
        return None
    picture, text = built
    if target is not None:
        return await ctx.tg.send_photo(picture, caption=text, thread_id=target.thread_id, chat_id=target.chat_id)
    return await _push(ctx, picture, text)


async def _push(ctx: AppContext, picture: bytes, text: str) -> int | None:
    from planner.services.notify import in_quiet_hours
    from planner.services.stickers import send_random

    notifier, now = ctx.notifier, ctx.clock.now()
    reason = None
    if await notifier.mutes.is_muted(SUMMARY, now):
        reason = "muted"
    elif in_quiet_hours(now, await notifier.kv.get("quiet_hours")):
        reason = "quiet_hours"
    elif await notifier.sent_today() >= await notifier._limit():
        reason = "daily_limit"
    if reason:
        await notifier._log("monthly", False, reason)
        return None
    thread = await notifier.topics.thread_for("bot")
    msg_id = await ctx.tg.send_photo(picture, caption=text, thread_id=thread)
    await notifier._log("monthly", True)
    await send_random(ctx, thread_id=thread)
    return msg_id
