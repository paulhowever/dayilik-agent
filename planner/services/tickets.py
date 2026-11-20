
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from planner import logtag
from planner.settings import STATE, default_of
from planner.storage import log_tag
from planner.text.redact import redact
from planner.text.ru import clip

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

FOLDER = "tickets"
DAILY = 5  # tickets a day for a person; the owner has no cap
CHARS = 2000  # the complaint kept; past it cut with a mark
NEXT = f"{STATE}tickets:next"  # the process's counter, in the owner's base
LOCK = "tickets:lock"  # process extras: numbering and the daily count, one /bug at a time
SECRET_KEY = re.compile(r"(^|_)(token|password|pass|secret|cookie|session|caldav|ical|calendar|url|links?)($|_)")
MASK = "•••"

@dataclass
class Complaint:
    text: str
    quoted: str | None = None  # the bot's message he complains about (a reply to it or its forward)
    photos: list[str] = field(default_factory=list)  # Telegram file ids: the pictures stay in Telegram


def _main(ctx: AppContext) -> AppContext:
    """The process's context (the owner's): his counter, his chat, his quiet hours."""
    return ctx.access.main if ctx.access is not None else ctx


def _lock(main: AppContext) -> asyncio.Lock:
    lock = main.extras.get(LOCK)
    if lock is None:
        lock = main.extras[LOCK] = asyncio.Lock()
    return lock


def _version(ctx: AppContext) -> str:
    """«2026.11.20-3 abc1234» from data/.version (deploy/autoupdate.sh); «локально» without it."""
    try:
        words = ctx.shared_path(".version").read_text(encoding="utf-8").split(maxsplit=2)
    except OSError:
        return "локально"
    return " ".join(words[:2]) or "локально"


def _opened_today(folder: Path, day: str) -> int:
    n = 0
    for path in folder.glob("*.md"):
        try:
            head = path.read_text(encoding="utf-8")[:300]
        except OSError:
            continue
        n += f"\nopened: {day}" in head
    return n


def _row_time(value: str) -> str:
    try:
        return datetime.fromisoformat(value).strftime("%d.%m %H:%M")
    except ValueError:
        return value


def _one(text: Any, limit: int = 300) -> str:
    return clip(redact(str(text)), limit, squash=True)


async def _turns(ctx: AppContext, now: datetime) -> list[str]:
    rows = await ctx.db.fetchall(
        "SELECT role, text, created_at FROM assistant_turns WHERE created_at >= ? ORDER BY id DESC LIMIT 10",
        ((now - timedelta(hours=24)).isoformat(),))
    return [f"- {_row_time(r['created_at'])} {'он' if r['role'] == 'user' else 'бот'}: {_one(r['text'], 500)}"
            for r in reversed(rows)]


async def _captures(ctx: AppContext) -> list[str]:
    rows = await ctx.db.fetchall("SELECT text, lines, state, created_at FROM captures ORDER BY id DESC LIMIT 5")
    return [f"- {_row_time(r['created_at'])} [{r['state']}] «{_one(r['text'])}» → {_one(r['lines'], 500)}"
            for r in reversed(rows)]


async def _journal(ctx: AppContext) -> list[str]:
    groups = await ctx.db.fetchall(
        "SELECT group_id FROM journal GROUP BY group_id ORDER BY MAX(id) DESC LIMIT 10")
    out: list[str] = []
    for g in reversed(groups):
        rows = await ctx.db.fetchall(
            "SELECT ts, action, item_id, before, after, actor, undone FROM journal WHERE group_id = ? ORDER BY id",
            (g["group_id"],))
        for r in rows:
            undone = " (откачено)" if r["undone"] else ""
            out.append(f"- {_row_time(r['ts'])} {r['actor']} {r['action']} #{r['item_id']}{undone}: "
                       f"{_one(r['before'] or '-', 200)} → {_one(r['after'] or '-', 200)}")
    return out


async def _proactive(ctx: AppContext, now: datetime) -> list[str]:
    rows = await ctx.db.fetchall(
        "SELECT ts, kind, sent, reason FROM proactive_log WHERE ts >= ? ORDER BY id DESC LIMIT 60",
        ((now - timedelta(hours=48)).isoformat(),))
    return [f"- {_row_time(r['ts'])} {r['kind']}: {'ушло' if r['sent'] else 'нет'}"
            + (f" ({r['reason']})" if r["reason"] else "") for r in reversed(rows)]


async def _errors(ctx: AppContext, now: datetime) -> list[str]:
    rows = await ctx.db.fetchall(
        "SELECT at, key FROM usage_events WHERE kind = 'error' AND at >= ? ORDER BY id DESC LIMIT 30",
        ((now - timedelta(hours=24)).isoformat(),))
    return [f"- {_row_time(r['at'])} {r['key']}" for r in reversed(rows)]


async def _settings(ctx: AppContext) -> list[str]:
    """His settings that differ from the defaults; a secret's value (token, password, a calendar or a link) masked."""
    out: list[str] = []
    for r in await ctx.db.fetchall("SELECT key, value FROM settings ORDER BY key"):
        key = r["key"]
        if key.startswith(STATE):
            continue
        try:
            value = json.loads(r["value"])
        except ValueError:
            value = r["value"]
        if value == default_of(key):
            continue
        shown = MASK if SECRET_KEY.search(key) else _one(json.dumps(value, ensure_ascii=False), 200)
        out.append(f"- {key}: {shown}")
    return out


def _section(title: str, lines: list[str]) -> list[str]:
    return [f"## {title}", *(lines or ["- нет"]), ""]


async def render(ctx: AppContext, n: int, complaint: Complaint, now: datetime) -> str:
    tag = log_tag(ctx.owner.id)
    text = complaint.text
    if len(text) > CHARS:
        text = text[:CHARS] + f"\n…[обрезано: было {len(complaint.text)} знаков]"
    buffer = logtag.BUFFER.tail(tag)
    since = (now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M")
    until = (now + timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M")
    lines = [
        "---", "state: open", f"opened: {now.strftime('%Y-%m-%d %H:%M')}", f"version: {_version(ctx)}",
        "fixed_in:", f"author: {tag}", "---", "", f"# Тикет {n} · {tag}", "",
        "## Жалоба", text, *(f"фото: {p}" for p in complaint.photos), "",
        *_section("Сообщение бота", [complaint.quoted] if complaint.quoted else []),
        *_section("Обороты с ассистентом, 24 ч", await _turns(ctx, now)),
        *_section("Квитанции, последние 5", await _captures(ctx)),
        *_section("Журнал, 10 групп", await _journal(ctx)),
        *_section("Проактив, 48 ч", await _proactive(ctx, now)),
        *_section("Ошибки, 24 ч", await _errors(ctx, now)),
        *_section("Настройки не по умолчанию", await _settings(ctx)),
        *_section("Лог процесса, 30 мин (UTC)", ["```", *buffer, "```"] if buffer else []),
        "…", "```",
        f'journalctl CONTAINER_NAME=planner-bot --since "{since}" --until "{until}" | grep {tag}', "```", "",
    ]
    return "\n".join(lines)


async def write(ctx: AppContext, complaint: Complaint) -> tuple[int, Path] | None:
    complaint.text = redact(complaint.text)  # cards and codes, as before the model
    main = _main(ctx)
    now = ctx.clock.now()
    folder = ctx.path(FOLDER)
    async with _lock(main):
        if not ctx.runs_instance and folder.exists() and _opened_today(folder, now.date().isoformat()) >= DAILY:
            log.info("%s: ticket refused, daily cap", log_tag(ctx.owner.id))
            return None
        n = int(await main.kv.get(NEXT) or 0) + 1
        await main.kv.set(NEXT, n)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{n}.md"
        path.write_text(await render(ctx, n, complaint, now), encoding="utf-8")
    log.info("%s: ticket %d filed", log_tag(ctx.owner.id), n)
    return n, path
