"""Weekly summary (sun 18:00): the week in numbers plus a short comment by the review model, and a
separate plain message with the next week's draft in the owner's format («ПОНЕДЕЛЬНИК (тренировка)»).

The draft is only a view: the owner's pinned plan is the truth and is edited there. With plan_source = board the
plan is the bot's own week in summary: no draft, only the numbers.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from planner.features.proactive import routines
from planner.features.proactive.common import Target, active_between, day_start, deliver, hhmm, one_line, week_range
from planner.llm.base import LLMError
from planner.models import Item, ItemStatus, ItemType, stage_label
from planner.services import plan_input
from planner.services.agenda import trainings_done
from planner.services.dedupe import unique
from planner.text import importance, tone
from planner.text.answer import tidy
from planner.text.dates import WEEKDAY_UPPER, plan_week_monday
from planner.text.segment import normalize, segment_message
from planner.topics import IGNORED_ROLES, NO_LLM_ROLES, NON_PLAN_TOPICS

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

GYM = "gym"
MANY_IMPORTANT = 5  # «Важных N» once more than this many are active
UNDATED_NAMED = 3  # «Важное без даты»: names this many, the rest is «и ещё N»
LIST_LIMIT = 25
MAX_COMMENT = 800

WEEKLY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}
WEEKLY_SYSTEM = (
    "Ты пишешь короткий комментарий к итогам недели в личном планере. 2–4 предложения по-русски, "
    "нейтрально, без оценок, похвалы и мотивационных фраз. Опирайся только на данные ниже, числа бери "
    "только оттуда и не придумывай новых. Можно отметить, что чаще переносилось и что осталось открытым. "
    "Без markdown, списков и приветствий."
)


# --- week result --------------------------------------------------------------------------------

@dataclass
class WeekStats:
    monday: date
    done: list[Item] = field(default_factory=list)
    rolled: list[Item] = field(default_factory=list)
    dropped: list[Item] = field(default_factory=list)
    open: list[Item] = field(default_factory=list)
    trainings: int = 0
    routines_done: int = 0
    routines_planned: int = 0
    classes: int = 0
    stages: int = 0
    mood: float | None = None

    @property
    def empty(self) -> bool:
        return not (self.done or self.rolled or self.dropped or self.open or self.trainings or self.classes
                    or self.stages)


async def week_stats(ctx: AppContext, today: date) -> WeekStats:
    """Plan events since Monday (distinct items per kind) and active items still planned this week."""
    monday = today - timedelta(days=today.weekday())
    end = day_start(ctx, today + timedelta(days=1)).isoformat()  # a past week (vault_out) ends on its Sunday
    events = [e for e in await ctx.plan_events.since(day_start(ctx, monday)) if e["ts"] < end]
    by_kind: dict[str, dict[int, None]] = {}
    for e in events:
        if e["item_id"] is not None:
            by_kind.setdefault(e["kind"], {})[e["item_id"]] = None

    async def load(kind: str, status: ItemStatus | None = None) -> list[Item]:
        items = [await ctx.items.get(i) for i in by_kind.get(kind, {})]
        # a line reopened after closing counts as open, not as done or dropped as well
        return [i for i in items if i is not None and i.topic not in NON_PLAN_TOPICS
                and (status is None or i.status == status)]

    stats = WeekStats(monday, await load("day_closed", ItemStatus.DONE), await load("rolled_over"),
                      await load("dropped", ItemStatus.DROPPED))
    stats.open = [i for _, i in await active_between(ctx, monday, monday + timedelta(days=7), recurring=False)
                  if i.topic not in NON_PLAN_TOPICS]
    stats.trainings = await trainings_done(ctx, monday, monday + timedelta(days=7))
    if await ctx.kv.get("evening_check"):
        # The owner never marks classes: a planned one that has passed took place.
        by_day: dict[date, list[Item]] = {}
        for day, item in await active_between(ctx, monday, today + timedelta(days=1), types=(ItemType.EVENT,)):
            by_day.setdefault(day, []).append(item)
        happened = [i for items in by_day.values() for i in unique(ctx, items, one_day=True)
                    if i.topic not in NON_PLAN_TOPICS]
        stats.classes = sum(1 for i in happened if i.meta.get("schedule_key"))
        stats.open = [i for i in stats.open if i.type != ItemType.EVENT]
    stats.stages = sum(1 for e in events if e["kind"] == "stage_changed")
    stats.routines_done, stats.routines_planned = await routines.week_counts(ctx, monday, today)
    mood = await ctx.db.fetchval(
        "SELECT AVG(score) FROM day_scores WHERE day >= ? AND day <= ?", (monday.isoformat(), today.isoformat())
    )
    stats.mood = round(float(mood), 1) if mood is not None else None
    return stats


def stats_text(stats: WeekStats) -> str:
    lines = [
        f"📊 <b>Итог недели, {week_range(stats.monday)}</b>",
        f"Сделано: {len(stats.done)} · перенесено: {len(stats.rolled)} · снято: {len(stats.dropped)}",
    ]
    if stats.trainings:
        lines.append(f"Тренировок: {stats.trainings}")
    if stats.classes:
        lines.append(f"Пар: {stats.classes}")
    if stats.routines_planned:
        lines.append(f"Рутины: {stats.routines_done} из {stats.routines_planned}")
    if stats.stages:
        lines.append(f"Стадий учёбы пройдено: {stats.stages}")
    lines.append(f"Не закрыто из плана недели: {len(stats.open)}")
    if stats.mood is not None:
        lines.append(f"Средняя оценка дня: {stats.mood}")
    return "\n".join(lines)


def llm_content(stats: WeekStats) -> str:
    """Counts and item titles for the paid model; docs-topic items never leave the server."""
    sunday = stats.monday + timedelta(days=6)
    lines = [
        f"Неделя: {stats.monday:%d.%m}–{sunday:%d.%m.%Y}",
        f"Сделано: {len(stats.done)}", f"Перенесено: {len(stats.rolled)}", f"Снято: {len(stats.dropped)}",
        f"Не закрыто из плана недели: {len(stats.open)}", f"Тренировок: {stats.trainings}", f"Пар: {stats.classes}",
        f"Рутин выполнено: {stats.routines_done} из {stats.routines_planned}",
        f"Стадий учёбы пройдено: {stats.stages}",
    ]
    for title, items in (("Сделано", stats.done), ("Перенесено", stats.rolled), ("Снято", stats.dropped),
                         ("Не закрыто", stats.open)):
        names = [f"- {one_line(i.title)}" for i in items if i.topic not in NO_LLM_ROLES][:LIST_LIMIT]
        if names:
            lines += ["", f"{title}:", *names]
    return "\n".join(lines)


async def week_comment(ctx: AppContext, stats: WeekStats) -> str | None:
    """A few sentences from the review model; None on any LLM failure (the numbers go out anyway)."""
    if stats.empty:
        return None
    try:
        data = await ctx.llm.complete(
            "weekly_review", WEEKLY_SCHEMA, "text", system=tone.with_tone(WEEKLY_SYSTEM, await tone.part_of(ctx.kv)),
            content=llm_content(stats), max_tokens=1000,
        )
    except LLMError as exc:
        log.warning("weekly review comment skipped: %s", type(exc).__name__)
        return None
    text = data.get("text") if isinstance(data, dict) else None
    if not isinstance(text, str) or not text.strip():
        return None
    text = text.strip()
    if len(text) > MAX_COMMENT:
        text = text[:MAX_COMMENT].rsplit(" ", 1)[0] + "…"
    return text


# --- the level's lines ---------------------------------------------------------------------

async def _high_deeds(ctx: AppContext) -> list[Item]:
    """His active high deeds, dated or not, as «/dd важное» counts them: no notes, nothing outside his plan."""
    skip = NON_PLAN_TOPICS | IGNORED_ROLES | ({"me"} if ctx.forum else set())
    return unique(ctx, [i for i in await ctx.items.query(statuses=[ItemStatus.ACTIVE])
                        if i.type != ItemType.NOTE and i.topic not in skip and importance.rank(i.meta) == 0])


def many_line(high: list[Item]) -> list[str]:
    """«Важных 9 — может, что-то уже не горит?» once more than MANY_IMPORTANT dated ones are active: a line under a
    summary that goes out anyway, never a reason to send one. Undated deeds are not counted."""
    dated = [i for i in high if i.start_at is not None]
    return [f"Важных {len(dated)} — может, что-то уже не горит? /dd важное"] if len(dated) > MANY_IMPORTANT else []


async def undated_line(ctx: AppContext, high: list[Item]) -> list[str]:
    """With important_undated_weekly on, «Важное без даты: …» — the one place the bot names an undated deed by itself
    (an opt-in); only high ones, never ordinary
    or low. Switched on, it is his: it sends the Sunday summary even in a quiet week."""
    undated = sorted((i for i in high if i.start_at is None), key=lambda i: i.id or 0)
    if not undated or not await ctx.kv.get("important_undated_weekly"):
        return []
    named = ", ".join(escape(one_line(i.title)) for i in undated[:UNDATED_NAMED])
    rest = len(undated) - UNDATED_NAMED
    return [f"Важное без даты: {named}{f' и ещё {rest}' if rest > 0 else ''}"]


# --- next week's draft ---------------------------------------------------------------------------

@dataclass
class WeekDraft:
    monday: date
    plain: str
    entries: list[dict[str, Any]]  # segment of the draft -> item ids it stands for

    @property
    def empty(self) -> bool:
        return not any(e["items"] for e in self.entries)


def _with_time(ctx: AppContext, item: Item) -> str:
    title = one_line(item.title)
    t = hhmm(ctx, item)
    return f"{title} {t}" if t and t not in title else title


def item_label(ctx: AppContext, item: Item) -> str:
    """'лаба 3 матан (дедлайн)', 'собес 15:00', 'дз стата (задефать)'."""
    if item.type == ItemType.DEADLINE:
        t = hhmm(ctx, item)
        return f"{one_line(item.title)} (дедлайн{f' до {t}' if t else ''})"
    label = _with_time(ctx, item)
    if item.stage:
        label += f" ({stage_label(item.stage)})"
    return label


def training_label(ctx: AppContext, items: list[Item]) -> str:
    # brackets would end the header's "(...)" early
    return ", ".join(re.sub(r"[()]", "", _with_time(ctx, i)).strip() for i in items)


async def build_draft(ctx: AppContext, monday: date) -> WeekDraft:
    """Mon–Sun of the given week from active dated items (gym trainings go into the day header); an item without a
    date is never put into it (no reminders for undated)."""
    trainings: list[list[Item]] = [[] for _ in range(7)]
    lines: list[list[Item]] = [[] for _ in range(7)]
    for day, item in await active_between(ctx, monday, monday + timedelta(days=7)):
        if item.topic in NON_PLAN_TOPICS:  # matches are not the plan
            continue
        wd = (day - monday).days
        (trainings if item.topic == GYM else lines)[wd].append(item)
    trainings = [unique(ctx, day_items, one_day=True) for day_items in trainings]
    lines = [unique(ctx, day_items, one_day=True) for day_items in lines]

    text: list[str] = []
    keyed: dict[tuple[int, str], list[list[int]]] = {}
    for wd in range(7):
        header = WEEKDAY_UPPER[wd]
        if trainings[wd]:
            label = training_label(ctx, trainings[wd])
            header += f" ({label})"
            keyed.setdefault((wd, normalize(label)), []).append([i.id for i in trainings[wd] if i.id])
        text.append(header)
        for item in lines[wd]:
            label = item_label(ctx, item)
            text.append(f"- {label}")
            keyed.setdefault((wd, normalize(label)), []).append([item.id] if item.id else [])
    plain = "\n".join(text)

    entries = []
    for seg in segment_message(plain):
        bucket = keyed.get((seg.day, normalize(seg.text))) if seg.day is not None else None
        entries.append({"idx": seg.idx, "hash": seg.hash, "text": seg.text, "day": seg.day,
                        "items": bucket.pop(0) if bucket else []})
    return WeekDraft(monday, plain, entries)


def summary_text(stats: WeekStats, comment: str | None, draft: WeekDraft | None, notes: list[str] | None = None) -> str:
    """draft None: plan_source board, the week is the bot's post in summary — nothing to copy into a pin. notes: the
    level's lines (many_line, undated_line), right under the numbers."""
    parts = [stats_text(stats)]
    if notes:
        parts.append("\n".join(notes))
    if comment:
        parts.append(escape(tidy(comment)))
    if draft is None:
        return "\n\n".join(parts)
    if draft.empty:
        parts.append(f"На {week_range(draft.monday)} пока ничего не запланировано.")
    else:  # the owner's pinned plan is the truth: the draft is only what the bot knows
        parts.append(f"Ниже {week_range(draft.monday)} так, как её видит бот. Если что-то не так, "
                     "поправь свой закреп — бот перечитает его сам.")
    return "\n\n".join(parts)


async def run_weekly(ctx: AppContext, target: Target | None = None) -> tuple[int | None, int | None]:
    """Two messages (both count toward the daily limit). Returns their ids (None = not sent).

    The draft covers plan_week_monday(today): next week on Sat/Sun.
    A quiet week with an empty draft is not sent proactively."""
    today = ctx.clock.today()
    stats = await week_stats(ctx, today)
    draft: WeekDraft | None = None
    if not await plan_input.board(ctx):  # solo or a guest: no board posts, the draft is the week
        draft = await build_draft(ctx, plan_week_monday(today))
    high = await _high_deeds(ctx)
    undated = await undated_line(ctx, high)
    if target is None and stats.empty and not undated and (draft is None or draft.empty):
        return None, None
    notes = [*many_line(high), *undated]
    text = summary_text(stats, await week_comment(ctx, stats), draft, notes)
    first = await deliver(ctx, "weekly", text, target=target)
    second = None
    if draft is not None and not draft.empty:
        sent = await deliver(ctx, "weekly", escape(draft.plain), target=target)
        second = sent[1] if sent is not None else None
    return (first[1] if first else None), second
