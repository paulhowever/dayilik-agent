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
from planner.services.agenda import trainings_done
from planner.services.charts import signed
from planner.text.dates import MONTH_IN, MONTH_LOWER, MONTH_NAMES, week_monday
from planner.text.ru import fmt_decimal, plural

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

TOPIC_NAMES = {"itmo": "ИТМО", "summary": "план", "work": "работа"}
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
    portfolio: list[tuple[int, float]] = field(default_factory=list)  # (day of month, % to the first day)
    imoex: list[tuple[int, float]] = field(default_factory=list)
    prev_done: int | None = None  # closed in the month before, None when the bot did not run then
    # The lines dated in the month: closed, dropped and still open once their day passed; those closed on or
    # before their day; those dropped. Closures of lines dated elsewhere or undated count in `closed` only.
    dated: int = 0
    on_time: int = 0
    dropped: int = 0
    gym: bool = True  # he has gym days: the trainings tile shows even at zero

    @property
    def closed(self) -> int:
        return sum(self.done)

    @property
    def planned(self) -> int:
        return sum(self.total)

    @property
    def share(self) -> int | None:
        """Per cent of the month's dated lines closed on time; None without dated lines."""
        return round(100 * self.on_time / self.dated) if self.dated else None

    @property
    def best_day(self) -> int | None:
        best = max(range(self.days), key=lambda i: (self.done[i], -self.total[i]), default=None)
        return best + 1 if best is not None and self.done[best] >= 2 else None

    @property
    def streak(self) -> int:
        """Longest run of consecutive calendar days with something closed."""
        best = run = 0
        for done in self.done:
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


async def _dated(ctx: AppContext, first: date, end: date, today: date) -> tuple[int, int, int]:
    """(dated, on time, dropped) over the plan lines dated in [first, end): a closed line is on time when its last
    closing day is not after its date; an open one counts once its day has passed (still ahead: not yet)."""
    lines = [i for i in await ctx.items.query(
        statuses=(ItemStatus.ACTIVE, ItemStatus.DONE, ItemStatus.DROPPED), types=(ItemType.TASK, ItemType.DEADLINE),
        start_from=day_start(ctx, first - timedelta(days=1)), start_before=day_start(ctx, end + timedelta(days=1)),
        recurring=False) if _counted(i) and i.start_at and first <= ctx.clock.local(i.start_at).date() < end]
    closed_on: dict[int, date] = {}
    if ids := [i.id for i in lines if i.status == ItemStatus.DONE and i.id is not None]:
        for r in await ctx.db.fetchall(
                f"SELECT item_id, MAX(ts) AS ts FROM plan_events WHERE kind = 'day_closed' "
                f"AND item_id IN ({', '.join('?' for _ in ids)}) GROUP BY item_id", ids):
            closed_on[r["item_id"]] = ctx.clock.local(datetime.fromisoformat(r["ts"])).date()
    dated = on_time = dropped = 0
    for item in lines:
        due = ctx.clock.local(item.start_at).date() if item.start_at else today
        if item.status == ItemStatus.ACTIVE and due >= today:
            continue
        dated += 1
        if item.status == ItemStatus.DROPPED:
            dropped += 1
        elif item.status == ItemStatus.DONE:
            when = closed_on.get(item.id or 0) or (ctx.clock.local(item.updated_at).date() if item.updated_at else None)
            on_time += when is not None and when <= due
    return dated, on_time, dropped


async def _trainings(ctx: AppContext, first: date, end: date, today: date) -> tuple[list[int], list[str]]:
    """Per calendar week of the month: trainings that took place (agenda.trainings_done, as in the weekly
    summary and /gym)."""
    weeks: list[int] = []
    labels: list[str] = []
    monday = week_monday(first)
    while monday < end:
        lo, hi = max(monday, first), min(monday + timedelta(days=7), end, today + timedelta(days=1))
        weeks.append(await trainings_done(ctx, lo, hi) if lo < hi else 0)
        labels.append(f"{max(monday, first):%d.%m}")
        monday += timedelta(days=7)
    return weeks, labels


Series = list[tuple[int, float]]


def _pct(by_day: dict[str, dict[str, float]], qty: dict[str, float]) -> Series:
    """Value of `qty` units of each key per day, in % to the first day; a day counts once every key has a price."""
    values: list[tuple[int, float]] = []
    last: dict[str, float] = {}
    for day in sorted(by_day):
        priced = {k: v for k, v in by_day[day].items() if k in qty}
        if not priced:  # a day of another series only
            continue
        last.update(priced)
        if len(last) == len(qty):
            values.append((int(day[8:10]), sum(qty[k] * last[k] for k in qty)))
    if len(values) < 2 or not values[0][1]:
        return []
    return [(d, (v / values[0][1] - 1) * 100) for d, v in values]


async def _broker(ctx: AppContext, first: date, end: date) -> Series:
    """The broker's snapshots of the month (ctx.portfolio_series, the markets feature's) in % to the first one."""
    if ctx.portfolio_series is None:
        return []
    try:
        values = await ctx.portfolio_series(ctx, first, end)
    except Exception:  # noqa: BLE001 - markets feature on, its tables not yet made
        return []
    if len(values) < 2 or values[0][1] <= 0:
        return []
    return [(d.day, (v / values[0][1] - 1) * 100) for d, v in values]


async def _series(ctx: AppContext, first: date, end: date) -> tuple[Series, Series]:
    """(portfolio, IMOEX): both in % to their first day, by day of the month. The portfolio is the broker's daily
    snapshots when there are two in the month; else the manual holdings priced back through the month, only
    shares (rubles): crypto is priced in dollars and would be added to rubles. Neither: IMOEX is drawn alone."""
    broker = await _broker(ctx, first, end)
    try:
        positions = await ctx.db.fetchall("SELECT key, qty FROM portfolio_positions WHERE key LIKE 'share:%'")
    except Exception:  # noqa: BLE001 - markets feature off: no table
        positions = []
    qty = {r["key"]: float(r["qty"]) for r in positions}
    keys = [*qty, "index:IMOEX"]
    try:
        rows = await ctx.db.fetchall(
            f"SELECT key, day, price FROM market_history WHERE key IN ({', '.join('?' for _ in keys)}) "
            "AND day >= ? AND day < ? ORDER BY day", (*keys, first.isoformat(), end.isoformat()))
    except Exception:  # noqa: BLE001
        return broker, []
    by_day: dict[str, dict[str, float]] = {}
    for r in rows:
        by_day.setdefault(r["day"], {})[r["key"]] = float(r["price"])
    return broker or (_pct(by_day, qty) if qty else []), _pct(by_day, {"index:IMOEX": 1.0})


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
    month.dated, month.on_time, month.dropped = await _dated(ctx, first, end, today)
    month.trainings, month.week_labels = await _trainings(ctx, first, end, today)
    month.gym = bool(await ctx.kv.get("gym_days"))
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
    if ctx.runs_instance:  # the portfolio and IMOEX are the owner's: a guest's month is his plan alone
        month.portfolio, month.imoex = await _series(ctx, first, end)
    prev_first = month_of(first, previous=True)
    if started and started < day_start(ctx, prev_first + timedelta(days=20)).isoformat():
        prev_by_day, _ = await _closed_by_day(ctx, prev_first, first)
        month.prev_done = sum(prev_by_day.values())
    return month


def highlight(m: Month) -> str:
    """One finding, by priority: beat the last month, a streak, the best week, else «starting point»."""
    if m.prev_done is not None and m.closed > m.prev_done:
        return f"закрыл больше, чем в {MONTH_IN[m.first.month - 2]}: {m.closed} против {m.prev_done}"
    if m.streak >= 3:
        return f"{m.streak} {plural(m.streak, 'день', 'дня', 'дней')} подряд с закрытыми пунктами"
    weeks = [sum(m.done[i:i + 7]) for i in range(0, m.days, 7)]
    if weeks and max(weeks) >= 3:
        w = weeks.index(max(weeks))
        lo = m.first + timedelta(days=7 * w)
        hi = min(lo + timedelta(days=6), m.first + timedelta(days=m.days - 1))
        return f"лучшая неделя — {lo:%d.%m}–{hi:%d.%m}: {max(weeks)} закрыто"
    return "это точка отсчёта: со следующего месяца будет с чем сравнить"


def caption(m: Month) -> str:
    idx = m.first.month - 1
    head = f"Закрыто <b>{m.closed}</b> {plural(m.closed, 'пункт', 'пункта', 'пунктов')}"
    if m.share is not None and m.share >= 50:  # a weak share is not shown: the absolute number speaks for itself
        head += f", в срок {m.on_time} из {m.dated} ({m.share}%)"
    if m.best_day:
        head += f". Лучший день — <b>{m.best_day:02d}.{m.first.month:02d}</b>: {m.done[m.best_day - 1]} закрыто"
    since = f" <i>(бот считает с {m.tracked_from:%d.%m})</i>" if m.tracked_from else ""
    lines = [f"🗓 <b>{MONTH_NAMES[idx]} в цифрах</b>{since}", head + "."]
    if sum(m.trainings):
        lines.append(f"Тренировок: <b>{sum(m.trainings)}</b> 💪")
    lines.append(f"<b>Главное:</b> {escape(highlight(m))} ✨")
    details = []
    if m.closed_by_topic:
        details.append(" · ".join(f"{TOPIC_NAMES.get(t, t)} {n}"
                                  for t, n in sorted(m.closed_by_topic.items(), key=lambda p: -p[1])))
    if m.streak >= 2:
        details.append(f"Лучшая серия: {m.streak} {plural(m.streak, 'день', 'дня', 'дней')} подряд")
    known = [s for s in m.mood if s]
    if known:
        avg = fmt_decimal(f"{sum(known) / len(known):.1f}")
        details.append(f"Оценка дня: {avg} в среднем ({len(known)} "
                       f"{plural(len(known), 'ответ', 'ответа', 'ответов')})")
    if m.portfolio:
        line = f"Портфель: {signed(m.portfolio[-1][1])}% за месяц"
        details.append(line + (f" · IMOEX {signed(m.imoex[-1][1])}%" if m.imoex else ""))
    elif m.imoex:
        details.append(f"IMOEX: {signed(m.imoex[-1][1])}% за месяц")
    if m.dropped:
        details.append(f"Снято: {m.dropped}")
    if m.carried:
        details.append(f"В {MONTH_LOWER[(idx + 1) % 12]} переходит: {m.carried}")
    text = "\n".join(lines)
    if details:
        text += "\n<blockquote expandable>" + "\n".join(details) + "</blockquote>"
    return text if len(text) <= CAPTION_LIMIT else "\n".join(lines)[:CAPTION_LIMIT]


def tiles(m: Month) -> list[tuple[str, str]]:
    """The picture's big numbers: closed, the share on time of the dated lines, trainings, the month before."""
    out = [(str(m.closed), "закрыто пунктов")]
    if m.share is not None:
        out.append((f"{m.share}%", "в срок"))
    if m.gym or sum(m.trainings):  # no gym days and no training (a guest): no «0 тренировок»
        out.append((str(sum(m.trainings)), "тренировок"))
    if m.prev_done is not None:
        out.append((str(m.prev_done), f"в {MONTH_IN[m.first.month - 2]}"))
    return out


async def build_monthly(ctx: AppContext, first: date) -> tuple[bytes, str] | None:
    from planner.features.proactive.monthly_chart import ChartData, render

    m = await gather(ctx, first)
    if m.closed == 0 and sum(m.trainings) == 0:
        return None
    data = ChartData(first.year, first.month, f"{MONTH_NAMES[first.month - 1]} {first.year}", tiles(m), m.done, m.total,
                     m.best_day, m.trainings, len(await ctx.kv.get("gym_days") or []) or None, m.mood,
                     m.portfolio, m.imoex, m.week_labels)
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
    """Through the notifier (mute of summary, quiet hours, the daily limit, proactive_log), into the feed."""
    from planner.services.stickers import send_random

    msg_id = await ctx.notifier.send_photo("monthly", picture, text, topic="feed", mute_topic=SUMMARY)
    if msg_id is not None:
        await send_random(ctx, thread_id=await ctx.feed_thread())
    return msg_id
