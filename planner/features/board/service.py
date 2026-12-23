"""The two live plan messages: itmo (open study work by date) and summary (a calendar of fourteen days from today,
everything dated on its day — classes, study, his own items, routines, a count of the matches — with its link, then
later and undated). Rendered from the items, edited in place
when the text changed, sent again once when the message is gone.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from html import unescape
from typing import TYPE_CHECKING, Any

from planner.models import Item, ItemStatus, ItemType
from planner.services import days, plan_input, subjects
from planner.services.dedupe import unique
from planner.services.notify import in_quiet_hours
from planner.services.agenda import DAY_TYPES, hhmm, local_day
from planner.text import importance
from planner.text.dates import MONTH_SHORT, WEEKDAY_SHORT, fmt_day
from planner.text.links import linked, source_link
from planner.text.study import when as study_when, work_url
from planner.text.subjects import named_in
from planner.text.ru import plural
from planner.tg import send_silently
from planner.topics import IGNORED_ROLES, NON_PLAN_TOPICS, plan_post

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.bus import ItemEvent

log = logging.getLogger(__name__)

STATE = "state:plan_board"  # role -> {id, thread, hash}: the message and the hash of the text it shows
LIMIT = 4096  # Telegram's message, in UTF-16 units of the text after the markup
DEBOUNCE = 5.0  # seconds after the last item change: longer would show a closed item long after the answer
MAX_WAIT = 20.0  # …but no later than this after the first one, however long the changes go on
RETRY = 120.0  # seconds before a refused refresh is tried again
RETRIES = 5  # then the next change or the daily job
DAYS = 14  # the days of the summary message, today first; later ones go to «Позже»
WINDOW = 3  # the private chat's plan message: today, tomorrow, the day after
DM = "dm"  # its role in STATE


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
    tight: bool = False  # the head follows the previous block without an empty line
    low: list[str] = field(default_factory=list)  # the lines of «не горит» deeds: fit cuts them first


def _render(head: str, sections: list[Section], tail: str | None = None) -> str:
    text = head
    for s in sections:
        lines = s.lines + ([f"…показано {len(s.lines)} из {len(s.lines) + s.hidden}"] if s.hidden else [])
        if not lines and s.empty is None:
            continue
        body = "\n".join(lines or [s.empty or ""])
        gap = "\n" if s.tight else "\n\n"
        text += f"\n{body}" if s.head is None else f"{gap}{s.head}\n{body}"
    return f"{text}\n\n{tail}" if tail else text


def _section(head: str | None, rows: list[tuple[str, Item]], empty: str | None = None, **kw: Any) -> Section:
    """A section of (line, item) rows; the lines of «не горит» deeds are the first to go."""
    return Section(head, [line for line, _ in rows], empty,
                   low=[line for line, i in rows if importance.is_low(i.meta)], **kw)


def fit(head: str, sections: list[Section], tail: str | None, cut: list[int]) -> str:
    """The text under LIMIT: the «не горит» lines of the sections in `cut` go first, then their tails in `cut`
    order, each with «…показано N из M»."""
    text = _render(head, sections, tail)
    while visible_len(text) > LIMIT:
        section = next((sections[i] for i in cut if sections[i].low), None)
        if section is not None:
            section.lines.remove(section.low.pop())
        elif (section := next((sections[i] for i in cut if sections[i].lines), None)) is not None:
            section.lines.pop()
        else:
            break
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


def affects(event: ItemEvent) -> bool:
    """The change can touch a message: an open dated-kind item before or after it (a match too: its day's count),
    not a note."""
    return any(i is not None and i.status == ItemStatus.ACTIVE and i.type in DAY_TYPES
               for i in (event.item, event.before))


@dataclass(frozen=True)
class Naming:
    """How the board names a subject: his short of it (services/subjects.shorts), and what reads a subject
    in a title — his glossary and the subject's words."""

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


def study_title(item: Item, names: Naming | None = None) -> str:
    """«матан: ЛР4 …»: the subject (his short of it) unless the title already says it; plain text."""
    title = " ".join(item.title.split())
    if item.subject:
        said = names.prefix(item.subject, title) if names is not None else (
            None if item.subject.lower() in title.lower() else item.subject)
        if said:
            title = f"{said}: {title}"
    return title


def study_line(ctx: AppContext, item: Item, *, link: bool = True, names: Naming | None = None) -> str:
    """«матан: ЛР4 … · до ср, 4 нояб»: the study title, the work's page linked."""
    label = linked(study_title(item, names), work_url(item) if link else None)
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
    """Events (what is on a day: classes, tests, labs), then deadlines («до …»), by date, then undated:
    the kind is the item's type, the one that gives a line its «до»."""
    def line(i: Item) -> tuple[str, Item]:
        return f"• {'⚠️ ' if _overdue(ctx, i) else ''}{importance.mark(i.meta)}{study_line(ctx, i, names=names)}", i

    def dated(deadline: bool) -> list[tuple[str, Item]]:
        return [line(i) for i in study if i.start_at and (i.type == ItemType.DEADLINE) == deadline]
    undated = [line(i) for i in sorted(study, key=lambda i: importance.rank(i.meta)) if not i.start_at]
    sections = [Section(None, [], "открытого нет" if not study else None), _section("<b>События</b>", dated(False)),
                _section("<b>Дедлайны</b>", dated(True)), _section("<b>Без даты</b>", undated)]
    return fit("🎓 <b>Учёба</b>", sections, None, cut=[3, 2, 1])


def _url(item: Item, own: bool) -> str | None:
    """Where a line of the plan leads: the class's online link (class_links or my.itmo's, the myitmo feature),
    the work's page, his own message the item came from (own: in the group only)."""
    link = item.meta.get("link")
    if isinstance(link, str) and link.startswith(("https://", "http://")):
        return link
    return work_url(item) or (source_link(item) if own else None)


def _label(item: Item, names: Naming | None, own: bool) -> str:
    title = study_title(item, names) if item.topic == "itmo" else " ".join(item.title.split())
    return linked(title, _url(item, own))


def _dated(ctx: AppContext, item: Item, label: str, mark: str = "") -> str:
    """«• ⚠️ ср, 14 окт, 18:00 · ⏳ отчёт»: a line of «Позже» or of overdue work, its day said."""
    assert item.start_at is not None
    day = fmt_day(ctx.clock.local(item.start_at), ctx.clock.today())
    time = hhmm(ctx, item)
    deadline = ("⏳ " if item.type == ItemType.DEADLINE else "") + importance.mark(item.meta)
    return f"• {mark}{day}{f', {time}' if time else ''} · {deadline}{label}"


def _day_head(day: date, today: date) -> str:
    """«<b>ВТ · 3 нояб</b> · сегодня»."""
    head = f"<b>{WEEKDAY_SHORT[day.weekday()].upper()} · {day.day} {MONTH_SHORT[day.month - 1]}</b>"
    return head + (" · сегодня" if day == today else "")


def _counts(later: int, undated: int) -> str | None:
    """«Позже: 4 · без даты: 2 — /week, /dd», only the counts there are."""
    said = [(f"{word}: {n}", command) for word, n, command in
            (("позже", later, "/week"), ("без даты", undated, "/dd")) if n]
    if not said:
        return None
    text = " · ".join(part for part, _ in said)
    return f"{text[0].upper()}{text[1:]} — {', '.join(command for _, command in said)}"


def _shows(item: Item) -> bool:
    """A line of the summary: not a match (counted instead), not a topic the bot ignores."""
    return item.topic not in NON_PLAN_TOPICS and item.topic not in IGNORED_ROLES


async def summary_text(ctx: AppContext, names: Naming | None = None, *, window: int | None = None) -> str:
    """Fourteen days from today, each with its head and «—» when empty: everything dated on its day (classes,
    study, his own items, routines; services/days, the renderer of /week) with its link, the matches one count;
    overdue work in today with ⚠️, an event of several days on each of its days. Then later and undated (the board may
    list them). Over the limit go: later, undated, the days from the end, today last.

    window: a personal chat's plan of that many days, 2 or more: the head counts
    today and tomorrow, a day also has its ctx.day_sections lines, his own messages are not linked, later and undated
    are counts."""
    own = window is None
    count = DAYS if window is None else window
    today = ctx.clock.today()
    by_day = await days.by_day(ctx, today, count)
    overdue = [(_dated(ctx, i, _label(i, names, own), "⚠️ "), i) for i in await days.overdue(ctx, today)]  # today, first
    extra: dict[date, list[tuple[str, Item]]] = {day: [] for day in by_day}  # a long event's days after its first
    later: list[tuple[str, Item]] = []
    undated: list[tuple[str, Item]] = []
    for item in await ctx.items.query(statuses=[ItemStatus.ACTIVE], types=DAY_TYPES, recurring=False):  # by date
        if not _shows(item):
            continue
        label = _label(item, names, own)
        if item.start_at is None:
            undated.append((f"• {importance.mark(item.meta)}{label}", item))
            continue
        start = local_day(ctx, item.start_at)
        last = local_day(ctx, item.end_at) if item.type == ItemType.EVENT and item.end_at else start
        for day in extra:  # its first day in view is by_day's, unless it began before today
            if max(start + timedelta(days=1), today) <= day <= last:
                extra[day].append((f"• {importance.mark(item.meta)}{label}", item))
        if item.meta.get("schedule_key"):
            continue  # a class is on its day or nowhere
        if start >= today + timedelta(days=count):
            later.append((_dated(ctx, item, label), item))
    undated.sort(key=lambda row: importance.rank(row[1].meta))
    sections = []
    for day, items in by_day.items():
        rows = (overdue if day == today else []) + extra[day] + [
            (days.line(ctx, i, _label(i, names, own)), i) for i in items if _shows(i)]
        section = _section(_day_head(day, today), rows, "—", tight=not own and day != today)
        matches = sum(1 for i in items if i.topic in NON_PLAN_TOPICS)
        if matches:
            section.lines.append(f"• ⚽ {matches} {plural(matches, 'матч', 'матча', 'матчей')}")
        if not own:
            for lines in ctx.day_sections:
                section.lines += await lines(ctx, day)
        sections.append(section)
    head, cut = "🗂 <b>План</b>", list(range(count - 1, -1, -1))
    if own:
        return fit(head, [*sections, _section("<b>Позже</b>", later), _section("<b>Без даты</b>", undated)], None,
                   cut=[count, count + 1, *cut])
    head += f" · сегодня {len(sections[0].lines)}, завтра {len(sections[1].lines)}"
    return fit(head, sections, _counts(len(later), len(undated)), cut=cut)


# --- the messages --------------------------------------------------------------------------------------------

async def pins(ctx: AppContext) -> bool:
    """The bot pins its plan message itself: a guest's (his private chat, his own group) and a solo owner's, while
    bot_pins is on; never in the owner's planner group (he pins there himself)."""
    if ctx.runs_instance and ctx.owner.chat_id is not None:
        return False
    return bool(await ctx.kv.get("bot_pins"))


def blank(text: str) -> bool:
    """A window with nothing in it: every day «—» and no later or undated count."""
    return all(line.startswith("<b>") or line in ("—", "") for line in text.split("\n")[1:])


async def _quiet(ctx: AppContext) -> bool:
    return in_quiet_hours(ctx.clock.now(), await ctx.kv.get("quiet_hours") or "00:00-00:00")


async def _put(ctx: AppContext, state: dict[str, Any], role: str, text: str, force: bool,
               pin: bool = False) -> None:
    """Edit the role's message when its text changed (force: always, so a deleted one is found); send a new one
    once when it is gone or the topic moved. An unbound topic gets nothing, never General instead."""
    thread = await ctx.topics.thread_for(role)
    if thread is None:
        if state.pop(role, None) is not None:
            await ctx.kv.set(STATE, state)
        return
    entry = state.get(role) or {}
    if entry.get("id") and entry.get("chat", ctx.owner.chat_id) != ctx.owner.chat_id:
        entry = {}  # made in a group he left: its id means nothing here (the old message stays there)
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
    if not ctx.runs_instance:  # a guest's group: made silently, not empty, not in his quiet hours (like his private)
        if role == "summary" and blank(text) or await _quiet(ctx):
            return
        msg_id = await send_silently(ctx.tg, text, thread_id=thread)
    else:
        with plan_post(role):
            msg_id = await ctx.tg.send(text, thread_id=thread)
    state[role] = {"id": msg_id, "thread": thread, "hash": new_hash}
    if not ctx.runs_instance:  # a guest's groups change («верни в личку», another group): whose id this is
        state[role]["chat"] = ctx.owner.chat_id
    await ctx.kv.set(STATE, state)
    if pin:  # once, when it is made: unpinned by him, it is not pinned again
        await ctx.tg.pin(msg_id)


async def _drop(ctx: AppContext, state: dict[str, Any], role: str, chat_id: int | None) -> None:
    """Unpin and delete a plan message no longer shown (pins off; his private chat's once he moved to his group)."""
    entry = state.pop(role, None) or {}
    if entry.get("id"):
        await ctx.tg.unpin(int(entry["id"]), chat_id=chat_id)
        await ctx.tg.delete(int(entry["id"]), chat_id=chat_id)
    await ctx.kv.set(STATE, state)


async def unpin_group(ctx: AppContext) -> None:
    """bot_pins off in a guest's own group: the bot takes off the pins it made there (the messages stay, edited in
    place); the owner's group has no pin of the bot's to take off."""
    if ctx.runs_instance or ctx.owner.chat_id is None:
        return
    state = await ctx.kv.get(STATE) or {}
    for role in ("summary", "itmo"):
        entry = state.get(role) or {}
        if entry.get("id") and entry.get("chat", ctx.owner.chat_id) == ctx.owner.chat_id:
            await ctx.tg.unpin(int(entry["id"]))


async def _private(ctx: AppContext, state: dict[str, Any], force: bool) -> None:
    """His private chat's one plan message (a guest, a solo owner): WINDOW days, made silently and pinned once
    outside his quiet hours when there is something in it, edited in place since (an edit makes no sound)."""
    if not await pins(ctx):  # without the pin the message would scroll away: none at all
        if DM in state:
            await _drop(ctx, state, DM, None)
        return
    text = await summary_text(ctx, await naming(ctx), window=int(await ctx.kv.get("plan_pin_days") or WINDOW))
    entry = state.get(DM) or {}
    new_hash = digest(text)
    if entry.get("id"):
        if entry.get("hash") == new_hash and not force:
            return
        try:
            await ctx.tg.edit(int(entry["id"]), text)
        except LookupError:
            log.info("the private plan message is gone: a new one with the next change")
            state.pop(DM, None)
            await ctx.kv.set(STATE, state)
        else:
            state[DM] = {**entry, "hash": new_hash}
            await ctx.kv.set(STATE, state)
            return
    if blank(text) or await _quiet(ctx):
        return
    msg_id = await send_silently(ctx.tg, text)
    state[DM] = {"id": msg_id, "thread": None, "hash": new_hash}
    await ctx.kv.set(STATE, state)
    await ctx.tg.pin(msg_id)


async def refresh(ctx: AppContext, *, force: bool = False) -> None:
    """Both messages in a planner group: itmo, then summary; in a private chat its one window message."""
    if not await ctx.kv.get("plan_board"):
        return
    state = dict(await ctx.kv.get(STATE) or {})
    if ctx.owner.chat_id is None:
        await _private(ctx, state, force)
        return
    if DM in state and ctx.owner.id is not None:  # moved from his private chat to his group: the plan lives there now
        await _drop(ctx, state, DM, ctx.owner.id)
    study = await study_items(ctx)
    names = await naming(ctx)
    pin = await pins(ctx)
    await _put(ctx, state, "itmo", itmo_text(ctx, study, names), force, pin)
    await _put(ctx, state, "summary", await summary_text(ctx, names), force, pin)


NOWHERE = ("⚠️ План сейчас не видно нигде: plan_source = board (закрепы — не план), а сообщения плана выключены. "
           "Включи: /settings plan_board on")


async def nowhere_warning(ctx: AppContext) -> str | None:
    """/settings plan_source or plan_board: the warning when the plan is the board's and the board is off."""
    if await plan_input.board(ctx) and not await ctx.kv.get("plan_board"):
        return NOWHERE
    return None


class Board:
    """Item events mark the board dirty; one task refreshes it `delay` seconds after the last of them (MAX_WAIT after
    the first at the latest), so a message of ten lines is one edit. delay=None: no task (tests flush by hand).
    A refresh Telegram refused (429, a dropped connection, a refused edit) leaves the board dirty and is tried again
    RETRY seconds later (the 429's own wait if longer), RETRIES times; past that the next change or the 00:05 job
    tries again."""

    def __init__(self, delay: float | None = DEBOUNCE) -> None:
        self.delay = delay
        self.dirty = False
        self.failures = 0
        self._task: asyncio.Task[None] | None = None
        self._first = self._last = 0.0  # loop time of the changes the pending debounce waits for
        self._hold = 0.0  # loop time a refused refresh may be tried again at
        self._lock = asyncio.Lock()

    def touch(self, ctx: AppContext) -> None:
        first = self._task is None or not self.dirty  # not dirty with a task: it is refreshing, the change is the next
        self.dirty = True
        self.failures = 0  # a new change: a fresh set of retries
        if self.delay is None:
            return
        self._last = asyncio.get_running_loop().time()
        if first:
            self._first = self._last
        self._schedule(ctx)

    def _schedule(self, ctx: AppContext) -> None:
        if self.delay is not None and self._task is None:
            self._task = asyncio.create_task(self._later(ctx, self.delay))

    async def _later(self, ctx: AppContext, delay: float) -> None:
        """Wait, refresh, and only then give way to the next task (a change meanwhile, a retry): never two at once."""
        loop = asyncio.get_running_loop()
        # `delay` after the last change or MAX_WAIT after the first, never before a refused refresh may be tried again
        # (_hold). A timer whose end moves, not a poll: an Event would still need the same sleep
        while (left := max(min(self._last + delay, self._first + MAX_WAIT), self._hold)  # noqa: ASYNC110
               - loop.time()) > 0:
            await asyncio.sleep(left)
        try:
            await self.refresh(ctx)
            again = self.dirty
        except Exception as exc:
            self.failures += 1
            again = self.failures <= RETRIES
            asked = float(getattr(exc, "retry_after", 0) or 0)
            if delay:
                self._hold = loop.time() + (max(RETRY, asked) if again else asked)
            if again:
                log.warning("plan board refresh failed (%s): again later", type(exc).__name__)
            else:
                log.exception("plan board refresh failed %d times: left for the next change", self.failures)
        self._task = None
        if again:
            self._schedule(ctx)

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
