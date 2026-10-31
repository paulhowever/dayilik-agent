
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from planner.llm.base import LLMError
from planner.models import STAGE_LABELS, Item, ItemStatus, Stage
from planner.text.dates import WEEKDAY_UPPER, fmt_day
from planner.text.links import message_link
from planner.topics import NO_LLM_ROLES, topic_role

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

TOOLS = ("last", "count", "timeline", "search", "status")
TASK = "history_answer"
MAX_LINES = 20
LINKS_SHOWN = 5
LINE_CHARS = 200
DEFAULT_DAYS = {"count": 30, "timeline": 7}
_ENDINGS_RE = re.compile(r"(ами|ями|ого|его|ому|ему|ыми|ими|ах|ях|ов|ев|ей|ой|ий|ый|ая|яя|ое|ее|ую|юю|ам|ям|"
                         r"ом|ем|у|ю|а|я|ы|и|е|о|ь)$")
ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}
SYSTEM = """Ты отвечаешь владельцу личного бота-планера на вопрос о его прошлом: что и когда он делал, писал, \
сдавал. Ниже — строки, которые бот нашёл в его плане и сообщениях (дата · топик · текст). Отвечай по-русски, \
коротко, 1–3 предложения, только по этим строкам: даты и числа бери из них, ничего не придумывай; если строки \
не отвечают на вопрос, так и скажи. Ссылки на сообщения не пиши — бот добавит их сам. Оформление — только \
<b> и <i>, без markdown."""


def prompt_part(topics: list[str]) -> str:
    return f"""…









{", ".join(topics)}…
"""


@dataclass(frozen=True)
class Query:
    tool: str
    words: str
    topic: str | None
    start: date | None
    end: date | None


@dataclass(frozen=True)
class Line:
    when: datetime
    topic: str
    text: str
    link: str | None
    mark: str = ""


def _day(raw: Any) -> date | None:
    try:
        return date.fromisoformat(str(raw or "").strip()[:10])
    except ValueError:
        return None


def from_answer(data: dict[str, Any], topics: list[str]) -> Query | None:
    """The tool the assistant's answer names, validated; None when there is none or it is unusable."""
    tool = str(data.get("tool") or "").strip().lower()
    if tool not in TOOLS:
        return None
    words = " ".join(str(data.get("tool_query") or "").split())[:120]
    raw_topic = str(data.get("tool_topic") or "").strip()
    topic = topic_role(raw_topic) if raw_topic else None
    if topic is not None and topic not in topics:
        topic = None  # an unknown or private topic widens the search, never opens another one
    start, end = _day(data.get("tool_from")), _day(data.get("tool_to"))
    if start and end and start > end:
        start, end = end, start
    if tool in ("last", "search", "status") and not words and topic is None:
        return None
    return Query(tool, words, topic, start, end)


def stems(words: str) -> list[str]:
    """Lower-case word stems for matching titles in code (SQLite LIKE folds ASCII only)."""
    out = []
    for w in re.findall(r"[0-9a-zа-яё]+", words.lower()):
        if w in ("and", "or", "not"):
            continue
        stem = _ENDINGS_RE.sub("", w) if len(w) > 3 else w
        out.append(stem if len(stem) >= 3 else w)
    return out


def _matches(text: str, groups: list[list[str]]) -> bool:
    low = text.lower()
    return not groups or any(all(s in low for s in g) for g in groups)


def _groups(words: str) -> list[list[str]]:
    return [g for g in (stems(part) for part in re.split(r"\s+OR\s+|\|", words)) if g]


def _item_line(ctx: AppContext, item: Item, when: datetime) -> Line:
    link = (message_link(item.source_chat_id, item.source_msg_id, item.source_thread_id)
            if item.source_chat_id and item.source_msg_id else None)
    mark = {ItemStatus.DONE: "сделано", ItemStatus.PROPOSED: "черновик"}.get(item.status, "")
    if item.stage and item.is_open:
        try:
            mark = f"этап: {STAGE_LABELS[Stage(item.stage)]}"
        except ValueError:
            pass
    return Line(ctx.clock.local(when), item.topic or "", " ".join(item.title.split()), link, mark)


async def _items(ctx: AppContext, q: Query, topics: list[str]) -> list[Item]:
    allowed = [q.topic] if q.topic else topics
    found = []
    groups = _groups(q.words)
    for item in await ctx.items.query():
        if item.topic not in allowed or item.topic in NO_LLM_ROLES or item.status == ItemStatus.DROPPED:
            continue
        if _matches(f"{item.title} {item.subject or ''}", groups):
            found.append(item)
    return found


def _bounds(ctx: AppContext, q: Query) -> tuple[datetime, datetime]:
    today = ctx.clock.today()
    days = DEFAULT_DAYS.get(q.tool, 30)
    start = q.start or (q.end - timedelta(days=days) if q.end else today - timedelta(days=days))
    end = (q.end or today) + timedelta(days=1)
    tz = ctx.clock.tz
    return datetime.combine(start, datetime.min.time(), tz), datetime.combine(end, datetime.min.time(), tz)


def _when(item: Item) -> datetime | None:
    if item.status == ItemStatus.DONE and item.updated_at is not None and (
            item.start_at is None or item.updated_at < item.start_at):
        return item.updated_at  # closed before its date: the day he did it
    return item.start_at or (item.updated_at if item.status == ItemStatus.DONE else None)


async def run(ctx: AppContext, q: Query, topics: list[str]) -> tuple[list[Line], str]:
    """The tool's lines (newest first, at most MAX_LINES) and a short line of what was counted."""
    now = ctx.clock.now()
    if q.tool == "search":
        start, end = (_bounds(ctx, q) if q.start or q.end else (None, None))
        found = await ctx.search.search(q.words, [q.topic] if q.topic else topics, start=start, end=end,
                                        limit=MAX_LINES)
        return [Line(ctx.clock.local(f.date), f.topic, f.text[:LINE_CHARS],
                     message_link(f.chat_id, f.msg_id, f.thread_id)) for f in found], ""
    items = await _items(ctx, q, topics)
    if q.tool == "status":
        open_ = [i for i in items if i.is_open and (i.start_at is None or i.start_at >= now - timedelta(days=60))]
        open_.sort(key=lambda i: i.start_at or now)
        return [_item_line(ctx, i, i.start_at or i.updated_at or now) for i in open_[:MAX_LINES]], \
            f"открыто: {len(open_)}"
    dated = [(w, i) for i in items if (w := _when(i)) is not None and w <= now]
    if q.tool == "last":
        if q.start or q.end:
            lo, hi = _bounds(ctx, q)
            dated = [(w, i) for w, i in dated if lo <= w < hi]
        dated.sort(key=lambda p: p[0], reverse=True)
        lines = [_item_line(ctx, i, w) for w, i in dated[:2]]
        if not lines:  # nothing in the plan: the last message about it
            found = await ctx.search.search(q.words, [q.topic] if q.topic else topics, limit=2)
            lines = [Line(ctx.clock.local(f.date), f.topic, f.text[:LINE_CHARS],
                          message_link(f.chat_id, f.msg_id, f.thread_id)) for f in found]
        return lines, ""
    lo, hi = _bounds(ctx, q)
    within = sorted(((w, i) for w, i in dated if lo <= w < hi), key=lambda p: p[0], reverse=True)
    period = f"{fmt_day(lo.date())} – {fmt_day((hi - timedelta(days=1)).date())}"
    lines = [_item_line(ctx, i, w) for w, i in within[:MAX_LINES]]
    if q.tool == "count":
        return lines, f"всего {len(within)} за {period}"
    return lines, f"за {period}"


def _fmt(line: Line) -> str:
    mark = f" ({line.mark})" if line.mark else ""
    return f"{fmt_day(line.when.date())} · {line.topic} · {line.text}{mark}"


def _links(lines: list[Line]) -> str:
    shown = [ln for ln in lines if ln.link][:LINKS_SHOWN]
    if not shown:
        return ""
    return "\n" + " · ".join(f'<a href="{escape(ln.link or "")}">{ln.when:%d.%m}</a>' for ln in shown)


def plain(lines: list[Line], summary: str, note: str = "") -> str:
    """The answer without the model: the found lines with their links."""
    head = f"Нашёл ({escape(summary)}):" if summary else "Нашёл:"
    rows = []
    for ln in lines[:10]:
        text = escape(_fmt(ln))
        rows.append(f'• <a href="{escape(ln.link)}">{text}</a>' if ln.link else f"• {text}")
    more = f"\n…и ещё {len(lines) - 10}" if len(lines) > 10 else ""
    return "\n".join([head, *rows]) + more + (f"\n<i>{escape(note)}</i>" if note else "")


def understood(q: Query) -> str:
    what = {"last": "последний раз", "count": "сколько раз", "timeline": "что было", "search": "сообщения",
            "status": "открытое"}[q.tool]
    parts = [what]
    if q.words:
        parts.append(f"«{q.words}»")
    if q.topic:
        parts.append(f"в {q.topic}")
    if q.start or q.end:
        parts.append(f"{q.start or '…'} – {q.end or '…'}")
    return " ".join(parts)


async def answer(ctx: AppContext, question: str, q: Query) -> str:
    """The reply (HTML) to a history question the assistant turned into a tool call."""
    from planner.services.assistant import to_html

    topics = await history_topics(ctx)
    lines, summary = await run(ctx, q, topics)
    log.info("history %s: %d lines", q.tool, len(lines))
    if not lines:
        return f"Не нашёл: искал {escape(understood(q))}."
    limit = int(await ctx.kv.get("history_daily_tokens") or 0)
    if await ctx.usage.task_tokens(ctx.clock.today(), TASK) >= limit:
        return plain(lines, summary, "лимит вопросов по истории на сегодня исчерпан, дальше — только ссылки")
    now = ctx.clock.now()
    content = "\n".join([
        f"Сегодня {WEEKDAY_UPPER[now.weekday()].lower()}, {now:%d.%m.%Y}.",
        f"Вопрос: {question}",
        f"Бот искал: {understood(q)}" + (f"; {summary}" if summary else ""),
        "Найденные строки (свежие сверху):",
        *(f"{n}. {_fmt(ln)}" for n, ln in enumerate(lines, 1)),
    ])
    try:
        data = await ctx.llm.complete(TASK, ANSWER_SCHEMA, "text", system=SYSTEM, content=content, max_tokens=600)
    except LLMError as exc:
        log.warning("history answer failed: %s", type(exc).__name__)
        return plain(lines, summary)
    text = str(data.get("text") or "").strip()
    if not text:
        return plain(lines, summary)
    return to_html(text) + _links(lines)


async def history_topics(ctx: AppContext) -> list[str]:
    return [t for t in await ctx.kv.get("history_topics") or [] if t not in NO_LLM_ROLES]
