"""/pairs, /dd and /day of the study work, for a person and for the groupmates' chat: code from the plan, no model."""

from __future__ import annotations

from datetime import date, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from planner.features.study.lines import open_items
from planner.models import ItemType
from planner.services.agenda import active_between, local_day
from planner.settings import SettingSpec, is_known
from planner.text.agenda_lines import dated_lines, due_line, lesson_line, title
from planner.text.dates import MONTH_SHORT, fmt_day, week_monday
from planner.text.study_query import Query, matches, parse_study_query

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from planner.clock import Clock
    from planner.context import AppContext
    from planner.models import Item

    Lessons = Callable[[date], Awaitable[list[Item]]]  # a day's classes
    Work = Callable[[], Awaitable[list[Item]]]  # the open study work, by date

TOMORROW = ("завтра", "tomorrow")
WEEK = ("неделя", "неделю", "week")
WEEKS = ("Эта неделя", "Следующая неделя", "Через неделю")  # then «Позже»
KINDS = (("🗓 события", True), ("⏳ дз и дедлайны", False))  # a week's events, then its homework and deadlines
HORIZON = 14  # the days of classes there are: my.itmo syncs DAYS_AHEAD, the study layer SUBJECT_DAYS
LIMIT = 3800  # a Telegram message is 4096 characters; the rest of /dd is cut with a count


def words(value: Any) -> list[str]:
    """A list setting typed by hand: words, a comma or a space between them."""
    raw = value if isinstance(value, list) else str(value or "").replace(",", " ").split()
    return [str(v).strip().lower() for v in raw if str(v).strip()]


# The setting of the feature that shows these lists to a chat; read here, listed there.
GROUP_HIDE = SettingSpec("group_hide", [], words, doc="пары с этими словами не показывать в беседе")


async def _hide(ctx: AppContext) -> list[str]:
    return [str(w).lower() for w in await ctx.kv.get(GROUP_HIDE.key) or []] if is_known(GROUP_HIDE.key) else []


async def hidden(ctx: AppContext, item: Item) -> bool:
    """A class the groupmates never see (group_hide: by default English, their groups differ)."""
    return any(w in item.title.lower() for w in await _hide(ctx))


async def lessons_between(ctx: AppContext, start: date, end: date) -> dict[date, list[Item]]:
    """This context's classes of the days [start, end) (my.itmo, without group_hide), by day, in one read."""
    days: dict[date, list[Item]] = {}
    hide = await _hide(ctx)
    for day, i in await active_between(ctx, start, end):
        if i.meta.get("schedule_key") == "myitmo" and i.start_at is not None \
                and not any(w in i.title.lower() for w in hide):
            days.setdefault(day, []).append(i)
    return {d: sorted(found, key=lambda i: i.start_at) for d, found in days.items()}  # type: ignore[arg-type,return-value]


async def lessons_of(ctx: AppContext, day: date) -> list[Item]:
    """This context's classes of the day (my.itmo, without group_hide)."""
    return (await lessons_between(ctx, day, day + timedelta(days=1))).get(day, [])


def about(item: Item) -> str:
    """What a work item is about for «/dd стата»: its subject and its title («дз 2» of YAZ says YAZ by its subject)."""
    return f"{item.subject or ''} {item.title}"


def hint(arg: str, examples: str) -> str:
    """An argument that is not understood gets examples, never today's answer: a wrong day would be believed."""
    word = " ".join(arg.split())
    return f"Не понял «{escape(word[:40])}». Например: {examples}"


def beyond(ctx: AppContext, day: date) -> str | None:
    """«вижу до вс, 29 окт» for a day past the classes there are (a date already gone is next year's): never
    «пар нет» for a day nobody can see."""
    today = ctx.clock.today()
    if day < today + timedelta(days=HORIZON):
        return None
    return f"Расписание вижу до {fmt_day(today + timedelta(days=HORIZON - 1), today)}"


def _span_of(days: tuple[date, date], today: date) -> str:
    """«чт, 5 нояб» or «вс, 1 нояб – пт, 6 нояб»."""
    first, last = days
    return fmt_day(first, today) if first == last else f"{fmt_day(first, today)} – {fmt_day(last, today)}"


def _each(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


async def _window(ctx: AppContext, lessons: Lessons | None) -> dict[date, list[Item]]:
    """The classes there are, today and the HORIZON days on, by day (one read of this context's plan)."""
    today = ctx.clock.today()
    if lessons is None:
        return await lessons_between(ctx, today, today + timedelta(days=HORIZON))
    days: dict[date, list[Item]] = {}
    for day in _each(today, today + timedelta(days=HORIZON - 1)):
        if found := await lessons(day):
            days[day] = found
    return days


async def _read(ctx: AppContext, arg: str, classes: dict[date, list[Item]], work: list[Item],
                glossary: dict[str, str], examples: str) -> Query | str:
    """The argument as a query of these classes and this work, or a hint for one that names no day and no
    subject: a subject is only a class or a work they have, so the owner's glossary words never are."""
    names = sorted({" ".join(i.title.split()) for found in classes.values() for i in found}, key=str.lower)
    query = parse_study_query(arg, ctx.clock.today(), [*names, *(i.title for i in work)], glossary)
    if query.rest or (query.days is None and query.subject is None):  # a word it did not read: never a guess
        return hint(arg, examples)
    return query


def _within(ctx: AppContext, days: tuple[date, date]) -> tuple[date, date, str | None]:
    """The days clipped to what can be seen, with «вижу до …» when they were."""
    first, last = days
    seen = ctx.clock.today() + timedelta(days=HORIZON - 1)
    return first, min(last, seen), beyond(ctx, last)


async def pairs_text(ctx: AppContext, arg: str, *, lessons: Lessons | None = None) -> str:
    """«/pairs», «/pairs 4 ноября», «/pairs неделя», «/pairs стата», «/pairs стата в чт». lessons: where the
    classes come from (default: this context's plan; another person's: the owner's study layer, features/study)."""
    today = ctx.clock.today()
    word = arg.strip().lower()
    if not word or word in TOMORROW:
        day = today + timedelta(days=1 if word else 0)
        return _pairs_of(ctx, day, await lessons(day) if lessons is not None else await lessons_of(ctx, day))
    classes = await _window(ctx, lessons)
    glossary = await ctx.glossary.all()
    if word in WEEK:
        query: Query | str = Query((today, today + timedelta(days=6)), None, None, "")
    else:
        query = await _read(ctx, arg, classes, [], glossary, "/pairs 4 ноября, /pairs в чт, /pairs стата, "
                                                             "/pairs неделя")
    if isinstance(query, str):
        return query
    first, last, note = _within(ctx, query.days or (today, today + timedelta(days=HORIZON - 1)))
    if far := beyond(ctx, first):
        return f"🎓 {far}"
    picked = {d: [i for i in classes.get(d, []) if matches(query, i.title, glossary)] for d in _each(first, last)}
    if first == last:
        text = _pairs_of(ctx, first, picked[first], query.name)
    elif blocks := [f"<b>{fmt_day(d, today)}</b>\n" + "\n".join(lesson_line(ctx.clock, i) for i in found)
                    for d, found in picked.items() if found]:
        text = "🎓 " + _clip(blocks)
    elif word in WEEK:
        text = "🎓 На неделе пар нет"
    else:
        about = f" по «{escape(query.name)}»" if query.name else ""
        text = f"🎓 {_span_of((first, last), today)}: пар{about} нет"
    return text + (f"\n\n{note}" if note else "")


def _pairs_of(ctx: AppContext, day: date, found: list[Item], name: str | None = None) -> str:
    today = ctx.clock.today()
    if not found:
        about = f" по «{escape(name)}»" if name else ""
        return f"🎓 {fmt_day(day, today)}: пар{about} нет"
    return f"🎓 <b>{fmt_day(day, today)}</b>\n" + "\n".join(lesson_line(ctx.clock, i) for i in found)


def _clip(blocks: list[str]) -> str:
    """The blocks joined, cut to LIMIT by whole lines from the end: «… и ещё 5»."""
    text = "\n\n".join(blocks)
    if len(text) <= LIMIT:
        return text
    lines = text.splitlines()
    kept: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > LIMIT:
            break
        kept.append(line)
        size += len(line) + 1
    hidden = sum(1 for line in lines[len(kept):] if line and not line.startswith(("<b>", "⚠️", *(k for k, _ in KINDS))))
    return "\n".join(kept).rstrip() + f"\n… и ещё {hidden}"


def current(clock: Clock, dated: list[tuple[date, Item]]) -> list[tuple[date, Item]]:
    """The dated rows without past events: nobody closes a test that has passed, the board drops it too;
    a multi-day event still on is today's, first."""
    today = clock.today()
    ongoing = [(today, i) for d, i in dated if i.type == ItemType.EVENT and d < today and i.end_at is not None
               and clock.local(i.end_at).date() >= today]
    return ongoing + [r for r in dated if r[1].type != ItemType.EVENT or r[0] >= today]


def week_blocks(clock: Clock, dated: list[tuple[date, Item]], marked: bool = False) -> list[str]:
    """Overdue work, then this week, the next two and later, each split into its events and its homework and
    deadlines (the kind is the item's type, as in the board's «🎓 Учёба»); both /dd draw it, rows already
    passed through current(). marked: «!» of a high deed, his own /dd only."""
    today = clock.today()
    monday = week_monday(today)
    blocks = []
    overdue = [r for r in dated if r[0] < today]
    if overdue:
        blocks.append("⚠️ <b>Просрочено</b>\n" + "\n".join(dated_lines(clock, overdue, countdown=False, marked=marked)))
    for n, label in enumerate((*WEEKS, "Позже")):
        start = monday + timedelta(weeks=n)
        end = start + timedelta(weeks=1) if n < len(WEEKS) else date.max
        rows = [r for r in dated if max(start, today) <= r[0] < end]
        if not rows:
            continue
        lines = [f"<b>{label}</b> · {_span(start)}" if n < len(WEEKS) else f"<b>{label}</b>"]
        for kind, event in KINDS:
            if found := [r for r in rows if (r[1].type == ItemType.EVENT) == event]:
                lines += [kind, *dated_lines(clock, found, marked=marked)]
        blocks.append("\n".join(lines))
    return blocks


def _span(monday: date) -> str:
    """«12–18 окт», «26 окт – 1 нояб»."""
    sunday = monday + timedelta(days=6)
    if monday.month == sunday.month:
        return f"{monday.day}–{sunday.day} {MONTH_SHORT[sunday.month - 1]}"
    return f"{monday.day} {MONTH_SHORT[monday.month - 1]} – {sunday.day} {MONTH_SHORT[sunday.month - 1]}"


async def dd_text(ctx: AppContext, arg: str = "", *, work: Work | None = None,
                  lessons: Lessons | None = None) -> str:
    """The open study work by weeks (Mon–Sun): overdue first, this week, the next two, later, undated last.
    «/dd стата», «/dd до пт»: the work of that subject, of those days (dated work only)."""
    items = await work() if work is not None else await open_items(ctx)
    today = ctx.clock.today()
    label = ""
    if arg.strip():
        glossary = await ctx.glossary.all()
        query = await _read(ctx, arg, await _window(ctx, lessons), items, glossary, "/dd стата, /dd до пт")
        if isinstance(query, str):
            return query
        items = [i for i in items if matches(query, about(i), glossary)]
        if query.days is not None:
            first, last = query.days
            items = [i for i in items if i.start_at is not None and first <= local_day(ctx, i.start_at) <= last]
        label = " · ".join(escape(p) for p in (query.name, query.days and _span_of(query.days, today)) if p)
        if not items:
            return f"📚 {label}: открытых дел по учёбе нет"
    if not items:
        return "📚 Открытых дел по учёбе нет"
    dated = current(ctx.clock, [(local_day(ctx, i.start_at), i) for i in items if i.start_at is not None])
    shown = len(dated) + sum(1 for i in items if i.start_at is None)
    blocks = [f"📚 <b>Открытое по учёбе</b>{f' · {label}' if label else ''} · {shown}",
              *week_blocks(ctx.clock, dated)]
    undated = [title(i) for i in items if i.start_at is None]
    if undated:
        blocks.append("<b>Без даты</b>\n" + "\n".join(undated))
    return _clip(blocks)


async def day_text(ctx: AppContext, arg: str = "", *, lessons: Lessons | None = None,
                   work: Work | None = None) -> str:
    return (await day_answer(ctx, arg, lessons=lessons, work=work))[0]


async def day_answer(ctx: AppContext, arg: str = "", *, lessons: Lessons | None = None,
                     work: Work | None = None) -> tuple[str, bool]:
    """Today and tomorrow: the classes and the study work due that day, then what is overdue (undated work and
    later days are /dd's). «/day 4.11», «/day до пт», «/day стата»: those days, that subject, no overdue.
    The flag: the answer is days (False for a hint or «вижу до …»: no sound clip for those)."""
    today = ctx.clock.today()
    open_work = await work() if work is not None else await open_items(ctx)
    labels = {today: "Сегодня", today + timedelta(days=1): "Завтра"}
    query: Query | None = None
    note = None
    glossary: dict[str, str] = {}
    if arg.strip():
        classes = await _window(ctx, lessons)
        glossary = await ctx.glossary.all()
        read = await _read(ctx, arg, classes, open_work, glossary, "/day 4 ноября, /day завтра, /day стата")
        if isinstance(read, str):
            return read, False
        query = read
        first, last, note = _within(ctx, query.days or (today, today + timedelta(days=1)))
        if far := beyond(ctx, first):
            return f"🗓 {far}", False
        days = {d: classes.get(d, []) for d in _each(first, last)}
    else:
        days = {d: await lessons(d) if lessons is not None else await lessons_of(ctx, d) for d in labels}
    dated = [(local_day(ctx, i.start_at), i) for i in open_work if i.start_at is not None
             and (query is None or matches(query, about(i), glossary))]
    blocks = []
    for day, found in days.items():
        lines = [lesson_line(ctx.clock, i) for i in found if query is None or matches(query, i.title, glossary)]
        lines += [due_line(ctx.clock, i) for due, i in dated if due == day]
        head = f"<b>{labels[day]}</b> · {fmt_day(day, today)}" if day in labels else f"<b>{fmt_day(day, today)}</b>"
        blocks.append(f"🗓 {head}\n" + "\n".join(lines or ["ни пар, ни дедлайнов"]))
    if query is None:
        overdue = [r for r in dated if r[0] < today]
        if overdue:
            blocks.append("⚠️ <b>Просрочено</b>\n" + "\n".join(dated_lines(ctx.clock, overdue, countdown=False)))
    return _clip(blocks) + (f"\n\n{note}" if note else ""), True
