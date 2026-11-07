
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from html import escape, unescape
from typing import TYPE_CHECKING, Any

from planner.models import Item, ItemStatus, ItemType
from planner.services import plan_input, subjects
from planner.services.dedupe import unique
from planner.services.agenda import DAY_TYPES, GYM, active_between, hhmm, local_day
from planner.text.dates import MONTH_SHORT, WEEKDAY_SHORT, fmt_day
from planner.text.links import linked, message_link
from planner.text.study import when as study_when, work_url
from planner.text.subjects import named_in
from planner.text.ru import plural
from planner.topics import IGNORED_ROLES, NON_PLAN_TOPICS, plan_post

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.bus import ItemEvent

log = logging.getLogger(__name__)

STATE = "state:plan_board"  # role -> {id, thread, hash}: the message and the hash of the text it shows
LIMIT = 4096  # Telegram's message, in UTF-16 units of the text after the markup
DEBOUNCE = 60.0
RETRY = 120.0
RETRIES = 5  # then the next change or the daily job
WEEK = 7  # the days of the summary message, today first; later ones go to «Позже»
BARE_TRAINING = frozenset({"тренировка", "тренировки", "трен", "зал", "…"})


def visible_len(html: str) -> int:
    """What Telegram counts against LIMIT: the text without tags, entities decoded, in UTF-16 units."""
    return len(unescape(re.sub(r"<[^>]+>", "", html)).encode("utf-16-le")) // 2


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@dataclass
class Section:
    head: str | None  # None: the lines follow the previous block directly
    lines: list[str]
    empty: str | None = None  # shown when there are no lines; None leaves the section out
    hidden: int = 0


def _render(head: str, sections: list[Section], tail: str | None = None) -> str:
    text = head
    for s in sections:
        lines = s.lines + ([f"…ещё {s.hidden}"] if s.hidden else [])
        if not lines and s.empty is None:
            continue
        body = "\n".join(lines or [s.empty or ""])
        text += f"\n{body}" if s.head is None else f"\n\n{s.head}\n{body}"
    return f"{text}\n\n{tail}" if tail else text


def fit(head: str, sections: list[Section], tail: str | None, cut: list[int]) -> str:
    text = _render(head, sections, tail)
    while visible_len(text) > LIMIT:
        section = next((sections[i] for i in cut if sections[i].lines), None)
        if section is None:
            break
        section.lines.pop()
        section.hidden += 1
        text = _render(head, sections, tail)
    return text


# --- what is shown -------------------------------------------------------------------------------------------

def _shown(ctx: AppContext, item: Item) -> bool:
    """Not a class (my.itmo, the schedule), not a routine, not an event already past."""
    if item.meta.get("schedule_key") or item.meta.get("rrule"):
        return False
    ended = item.end_at or item.start_at  # a trip that began earlier is still on until its end
    return not (item.type == ItemType.EVENT and ended is not None and local_day(ctx, ended) < ctx.clock.today())


async def study_items(ctx: AppContext) -> list[Item]:
    """Open study work of itmo, by date, undated last; one line per deed (twins: services/dedupe)."""
    items = await ctx.items.query(statuses=[ItemStatus.ACTIVE], topic="itmo", types=DAY_TYPES)
    return unique(ctx, [i for i in items if _shown(ctx, i)])


async def plan_items(ctx: AppContext) -> list[Item]:
    items = await ctx.items.query(statuses=[ItemStatus.ACTIVE], types=DAY_TYPES)
    return [i for i in items if i.topic != "itmo" and i.topic not in NON_PLAN_TOPICS
            and i.topic not in IGNORED_ROLES and _shown(ctx, i)]


def affects(event: ItemEvent) -> bool:
    return any(i is not None and i.status == ItemStatus.ACTIVE and i.type in DAY_TYPES
               and i.topic not in NON_PLAN_TOPICS for i in (event.item, event.before))


@dataclass(frozen=True)
class Naming:

    shorts: dict[str, str]
    glossary: dict[str, str]
    words: dict[str, list[str]]

    def prefix(self, subject: str, title: str) -> str | None:
        """The subject before the title, or None when the title already names it by any of its words."""
        if subject.lower() in title.lower() or named_in(title, [subject], self.glossary, self.words) == subject:
            return None
        return self.shorts.get(subject, subject)


async def naming(ctx: AppContext) -> Naming:
    return Naming(await subjects.shorts(ctx), await subjects.glossary(ctx), await subjects.words(ctx))


def study_line(ctx: AppContext, item: Item, *, link: bool = True, names: Naming | None = None) -> str:
    title = " ".join(item.title.split())
    if item.subject:
        said = names.prefix(item.subject, title) if names is not None else (
            None if item.subject.lower() in title.lower() else item.subject)
        if said:
            title = f"{said}: {title}"
    label = linked(title, work_url(item) if link else None)
    said = study_when(ctx.clock, item)
    return f"{label} · {said}" if said else label


def _ongoing(ctx: AppContext, item: Item) -> bool:
    """An event of several days that began earlier and is still on (a trip 14→18 seen on the 16th)."""
    return (item.type == ItemType.EVENT and item.start_at is not None and item.end_at is not None
            and local_day(ctx, item.start_at) < ctx.clock.today() <= local_day(ctx, item.end_at))


def _overdue(ctx: AppContext, item: Item) -> bool:
    return item.start_at is not None and local_day(ctx, item.start_at) < ctx.clock.today() \
        and not _ongoing(ctx, item)


def itmo_text(ctx: AppContext, study: list[Item], names: Naming | None = None) -> str:
    dated = [f"• {'⚠️ ' if _overdue(ctx, i) else ''}{study_line(ctx, i, names=names)}" for i in study if i.start_at]
    undated = [f"• {study_line(ctx, i, names=names)}" for i in study if not i.start_at]
    sections = [Section(None, dated, "открытого нет" if not study else None), Section("<b>Без даты</b>", undated)]
    return fit("🎓 <b>Учёба</b>", sections, None, cut=[1, 0])


def _title(item: Item) -> str:
    icon = "⏰ " if item.type == ItemType.DEADLINE else ""
    return icon + escape(" ".join(item.title.split()))


def _dated(ctx: AppContext, item: Item, mark: str = "") -> str:
    assert item.start_at is not None
    day = fmt_day(ctx.clock.local(item.start_at), ctx.clock.today())
    time = hhmm(ctx, item)
    return f"• {mark}{day}, {time} · {_title(item)}" if time else f"• {mark}{day} · {_title(item)}"


def _on_day(ctx: AppContext, item: Item) -> str:
    time = hhmm(ctx, item)
    return f"• {time} {_title(item)}" if time else f"• {_title(item)}"


def _study_tail(ctx: AppContext, study: list[Item], link: str | None, names: Naming | None = None) -> str:
    word = f'<a href="{escape(link, quote=True)}…' if link else "Учёба"
    if not study:
        return f"🎓 {word}…"
    n = len(study)
    dated = [i for i in study if i.start_at is not None]
    nearest = next((i for i in dated if not _overdue(ctx, i)), dated[0] if dated else None)
    text = f"🎓 {word}: {n} {plural(n, '…', '…', '…')}"
    return f"{text}…{study_line(ctx, nearest, link=False, names=names)}" if nearest else text


async def training_days(ctx: AppContext) -> set[date]:
    today = ctx.clock.today()
    found = await active_between(ctx, today, today + timedelta(days=WEEK), types=(ItemType.EVENT, ItemType.TASK),
                                 topic=GYM)
    return {day for day, _ in found}


def _day_head(day: date, today: date, training: bool) -> str:
    head = f"<b>{WEEKDAY_SHORT[day.weekday()].upper()} · {day.day} {MONTH_SHORT[day.month - 1]}</b>"
    return head + ("…" if training else "") + (" · сегодня" if day == today else "")


def _bare_training(ctx: AppContext, item: Item) -> bool:
    return item.topic == GYM and hhmm(ctx, item) is None and " ".join(item.title.lower().split()) in BARE_TRAINING


def summary_text(ctx: AppContext, plan: list[Item], study: list[Item], link: str | None,
                 trainings: set[date] | None = None, names: Naming | None = None) -> str:
    today = ctx.clock.today()
    days = [today + timedelta(days=n) for n in range(WEEK)]
    sections = [Section(_day_head(d, today, d in (trainings or set())), [], "—") for d in days]
    sections += [Section("<b>Позже</b>", []), Section("<b>Без даты</b>", [])]
    later, undated = WEEK, WEEK + 1
    for item in plan:
        if item.start_at is None:
            sections[undated].lines.append(f"• {_title(item)}")
            continue
        day = local_day(ctx, item.start_at)
        if _ongoing(ctx, item):
            assert item.end_at is not None
            last = min((local_day(ctx, item.end_at) - today).days, WEEK - 1)
            for n in range(last + 1):
                sections[n].lines.append(f"• {_title(item)}")
        elif day < today:
            sections[0].lines.append(_dated(ctx, item, "⚠️ "))
        elif day < today + timedelta(days=WEEK):
            if not _bare_training(ctx, item):
                sections[(day - today).days].lines.append(_on_day(ctx, item))
        else:
            sections[later].lines.append(_dated(ctx, item))
    cut = [later, undated, *range(WEEK - 1, -1, -1)]
    return fit("🗂 <b>План</b>", sections, _study_tail(ctx, study, link, names), cut=cut)


# --- the messages --------------------------------------------------------------------------------------------

async def _put(ctx: AppContext, state: dict[str, Any], role: str, text: str, force: bool) -> None:
    """Edit the role's message when its text changed (force: always, so a deleted one is found); send a new one
    once when it is gone or the topic moved. An unbound topic gets nothing, never General instead."""
    thread = await ctx.topics.thread_for(role)
    if thread is None:
        if state.pop(role, None) is not None:
            await ctx.kv.set(STATE, state)
        return
    entry = state.get(role) or {}
    new_hash = digest(text)
    if entry.get("id") and entry.get("thread") != thread:  # the topic moved: the old message must not stay
        await ctx.tg.delete(int(entry["id"]))
    elif entry.get("id"):
        if entry.get("hash") == new_hash and not force:
            return
        try:
            await ctx.tg.edit(int(entry["id"]), text)
        except LookupError:
            log.info("the plan message in %s is gone: sending a new one", role)
        else:
            state[role] = {**entry, "hash": new_hash}
            await ctx.kv.set(STATE, state)
            return
    with plan_post(role):
        msg_id = await ctx.tg.send(text, thread_id=thread)
    state[role] = {"id": msg_id, "thread": thread, "hash": new_hash}
    await ctx.kv.set(STATE, state)


async def refresh(ctx: AppContext, *, force: bool = False) -> None:
    if not await ctx.kv.get("plan_board") or ctx.owner.chat_id is None:
        return
    state = dict(await ctx.kv.get(STATE) or {})
    study = await study_items(ctx)
    names = await naming(ctx)
    await _put(ctx, state, "itmo", itmo_text(ctx, study, names), force)
    itmo = state.get("itmo")
    link = message_link(ctx.owner.chat_id, int(itmo["id"]), itmo["thread"]) if itmo else None
    text = summary_text(ctx, await plan_items(ctx), study, link, await training_days(ctx), names)
    await _put(ctx, state, "summary", text, force)


NOWHERE = ("⚠️ План сейчас не видно нигде: plan_source = board (закрепы — не план), а сообщения плана выключены. "
           "Включи: /settings plan_board on")


async def nowhere_warning(ctx: AppContext) -> str | None:
    """/settings plan_source or plan_board: the warning when the plan is the board's and the board is off."""
    if await plan_input.board(ctx) and not await ctx.kv.get("plan_board"):
        return NOWHERE
    return None


class Board:

    def __init__(self, delay: float | None = DEBOUNCE) -> None:
        self.delay = delay
        self.dirty = False
        self.failures = 0
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    def touch(self, ctx: AppContext) -> None:
        self.dirty = True
        self.failures = 0  # a new change: a fresh set of retries
        self._schedule(ctx, self.delay)

    def _schedule(self, ctx: AppContext, wait: float | None) -> None:
        if self.delay is None or self._task is not None:
            return
        self._task = asyncio.create_task(self._later(ctx, wait or 0))

    async def _later(self, ctx: AppContext, wait: float) -> None:
        await asyncio.sleep(wait)
        self._task = None
        try:
            await self.refresh(ctx)
        except Exception as exc:
            self.failures += 1
            if self.failures > RETRIES:
                log.exception("plan board refresh failed %d times: left for the next change", self.failures)
                return
            log.warning("plan board refresh failed (%s): again later", type(exc).__name__)
            later = max(RETRY, float(getattr(exc, "retry_after", 0) or 0)) if self.delay else 0
            self._schedule(ctx, later)

    async def flush(self, ctx: AppContext) -> None:
        """Wait for a scheduled refresh, or run a pending one now."""
        if self._task is not None:
            await self._task
        if self.dirty:
            await self.refresh(ctx)

    def cancel(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def refresh(self, ctx: AppContext, *, force: bool = False) -> None:
        async with self._lock:
            self.dirty = False
            try:
                await refresh(ctx, force=force)
            except Exception:
                self.dirty = True  # not shown yet: the next flush or retry draws it again
                raise
            self.failures = 0
