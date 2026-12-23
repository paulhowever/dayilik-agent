"""A person's ticket: his /bug becomes a file in his own folder and a card with
that file in the owner's private chat.

Everything in the file comes from the context of the one who complains: his complaint, the bot's message he complains
about, his last turns with the assistant, receipts, journal, proactive log, errors, settings that differ from the
defaults (secrets masked) and his own tagged log lines. Nothing of the owner's base or another person's, and nothing
of what he told the bot to remember (MEMORY). A person other than the owner first sees what the file carries and picks
«Отправить» or «Только жалобу» (the header and the complaint); until then nothing leaves, the complaint waits in his
own pending_inputs. The file names him by his log tag; his id is only in the card. The card goes through ping_owner;
in the owner's quiet hours it waits (state:tickets:waiting in the owner's base) and goes after them. Logs carry the
tag and the number, never the complaint."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from aiogram.exceptions import TelegramAPIError
from aiogram.types import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup

from planner import logtag
from planner.services.notify import in_quiet_hours, ping_owner
from planner.settings import STATE, default_of
from planner.storage import USERS, log_tag
from planner.text.redact import redact
from planner.text.ru import clip
from planner.text.schedule import hhmm

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage
    from planner.repo.small import PendingInput

log = logging.getLogger(__name__)

FOLDER = "tickets"
DAILY = 5  # tickets a day for a person; the owner has no cap
DAILY_OPEN = 2  # while the entry is open to anyone (access_open)
CHARS = 2000  # the complaint kept; past it cut with a mark
CARD_CHARS = 300  # the complaint as the card shows it: one line
NEXT = f"{STATE}tickets:next"  # the process's counter, in the owner's base
WAITING = f"{STATE}tickets:waiting"  # cards held back by the owner's quiet hours: [{"path", "card", "n"}]
LOCK = "tickets:lock"  # process extras: numbering and the daily count, one /bug at a time
TIMER = "tickets.waiting"  # the scheduler job that sends the held cards when his quiet hours end
RETRY = timedelta(minutes=5)  # a card Telegram refused outside the quiet hours: tried again this soon
SECRET_KEY = re.compile(r"(^|_)(token|password|pass|secret|cookie|session|caldav|ical|calendar|url|links?)($|_)")
MASK = "•••"
MEMORY = frozenset({"memory_facts", "memory_refused"})  # what the bot remembers about him: never in a ticket

ASK = "Опиши текстом, одним сообщением, что не так, — ответом на это."
ENOUGH = "На сегодня хватит, владелец уже читает пять. Завтра — снова можно."
ENOUGH_OPEN = "На сегодня хватит, владелец уже читает две. Завтра — снова можно."
SENT = "Передал владельцу (тикет {n})."
HELD = "Записал (тикет {n}): у владельца тихие часы, передам утром."
LATER = "Записал (тикет {n}), владельцу передам чуть позже."
IS_IT = "Это жалоба на сообщение бота?"
NOT_IT = "Понял, не жалоба."
PENDING = "ticket"  # pending_inputs kind: the answer to ASK
PREVIEW = "Владельцу уйдёт: {full}.\n«Только жалобу»: {only}."  # both lists come from _outline, as the file does
STALE = "Устарело, пришли /bug ещё раз."
# pending_inputs kind, keyed by the preview's message; no pending handler, so a text reply to it goes its usual way
HELD_BACK = "ticket_preview"
SEND, ONLY = "tk:send", "tk:only"  # the preview's buttons
NO_TEXT = "(без текста)"
REPLY = "ticket_reply"  # pending_inputs kind: the owner's answer to a ticket, payload {"n"}
ANSWER, CLOSE, QUIET = "tk:r:", "tk:c:", "tk:q:"  # the card's buttons + the ticket number
FIXED_LINE = "Починил то, о чём ты писал (тикет {n}), версия {version}."
SEEN_LINE = "Владелец посмотрел твой тикет {n}."
ASK_REPLY = "Тикет {n}: напиши ответом на это одно сообщение, оно уйдёт автору."
REPLIED = "Ушло автору."
GONE = "Автора уже нет, ответить некому."
NO_TICKET = "Тикета {n} нет."
NONE_OPEN = "Открытых тикетов нет."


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


async def _captures(ctx: AppContext, now: datetime) -> list[str]:
    rows = await ctx.db.fetchall("SELECT text, lines, state, created_at FROM captures ORDER BY id DESC LIMIT 5")
    return [f"- {_row_time(r['created_at'])} [{r['state']}] «{_one(r['text'])}» → {_one(r['lines'], 500)}"
            for r in reversed(rows)]


def _setting_key(value: str | None) -> str | None:
    """The setting a journal side holds ({"key", "value"}: a setting's or its /undo's), else None."""
    try:
        side = json.loads(value or "null")
    except ValueError:
        return None
    return str(side["key"]) if isinstance(side, dict) and "key" in side else None


def _journal_side(value: str | None) -> str:
    """One side of a journal row as the ticket shows it: a secret setting's value masked, as in the settings."""
    key = _setting_key(value)
    if key is not None and SECRET_KEY.search(key):
        return json.dumps({"key": key, "value": MASK}, ensure_ascii=False)
    return _one(value or "-", 200)


async def _journal(ctx: AppContext, now: datetime) -> list[str]:
    groups = await ctx.db.fetchall(
        "SELECT group_id FROM journal GROUP BY group_id ORDER BY MAX(id) DESC LIMIT 10")
    out: list[str] = []
    for g in reversed(groups):
        rows = await ctx.db.fetchall(
            "SELECT ts, action, item_id, before, after, actor, undone FROM journal WHERE group_id = ? ORDER BY id",
            (g["group_id"],))
        for r in rows:
            if {_setting_key(r["before"]), _setting_key(r["after"])} & MEMORY:
                continue
            undone = " (откачено)" if r["undone"] else ""
            out.append(f"- {_row_time(r['ts'])} {r['actor']} {r['action']} #{r['item_id']}{undone}: "
                       f"{_journal_side(r['before'])} → {_journal_side(r['after'])}")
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


async def _settings(ctx: AppContext, now: datetime) -> list[str]:
    """His settings that differ from the defaults; a secret's value (token, password, a calendar or a link) masked."""
    out: list[str] = []
    for r in await ctx.db.fetchall("SELECT key, value FROM settings ORDER BY key"):
        key = r["key"]
        if key.startswith(STATE) or key in MEMORY:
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


async def _log_lines(ctx: AppContext, now: datetime) -> list[str]:
    buffer = logtag.BUFFER.tail(log_tag(ctx.owner.id))
    return ["```", *buffer, "```"] if buffer else []


async def _server_command(ctx: AppContext, now: datetime) -> list[str]:
    since = (now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M")
    until = (now + timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M")
    return ["```", f'journalctl CONTAINER_NAME=planner-bot --since "{since}" --until "{until}" | '
            f"grep {log_tag(ctx.owner.id)}", "```"]


class Section(NamedTuple):
    title: str  # «## title» in the file
    word: str  # what the preview calls it
    lines: Callable[[AppContext, datetime], Awaitable[list[str]]] | None = None  # None: from the complaint itself


COMPLAINT = Section("Жалоба", "жалоба")
QUOTED = Section("Сообщение бота", "то сообщение бота")
DIAGNOSTICS = (
    Section("Обороты с ассистентом, 24 ч", "диалог за сутки", _turns),
    Section("Квитанции, последние 5", "последние 5 квитанций", _captures),
    Section("Журнал, 10 групп", "журнал изменений (было и стало)", _journal),
    Section("Проактив, 48 ч", "что бот писал сам за 48 часов", _proactive),
    Section("Ошибки, 24 ч", "ошибки за сутки", _errors),
    Section("Настройки не по умолчанию", "настройки не по умолчанию", _settings),
    Section("Лог процесса, 30 мин (UTC)", "строки лога о тебе за 30 минут", _log_lines),
    Section("Для сервера", "команда поиска в логе сервера", _server_command),
)


def _outline(complaint: Complaint, *, only: bool) -> list[Section]:
    """The sections the file of this complaint carries, in order: render writes them, preview names them."""
    return [COMPLAINT, *([QUOTED] if complaint.quoted else []), *(() if only else DIAGNOSTICS)]


def preview(complaint: Complaint) -> str:
    """What each button of a person's preview would send."""
    full, only = (", ".join(s.word for s in _outline(complaint, only=o)) for o in (False, True))
    return PREVIEW.format(full=full, only=only)


async def render(ctx: AppContext, n: int, complaint: Complaint, now: datetime, *, only: bool = False) -> str:
    """The ticket file: a header (state, opened, version, fixed_in), then _outline's sections; `only` is «Только
    жалобу»: the complaint and the bot's message he pointed at."""
    tag = log_tag(ctx.owner.id)
    text = complaint.text
    if len(text) > CHARS:
        text = text[:CHARS] + f"\n…[обрезано: было {len(complaint.text)} знаков]"
    lines = ["---", "state: open", f"opened: {now.strftime('%Y-%m-%d %H:%M')}", f"version: {_version(ctx)}",
             "fixed_in:", f"author: {tag}", "---", "", f"# Тикет {n} · {tag}", ""]
    for section in _outline(complaint, only=only):
        if section.lines is not None:
            body = await section.lines(ctx, now)
        elif section is COMPLAINT:
            body = [text, *(f"фото: {p}" for p in complaint.photos)]
        else:
            body = [complaint.quoted or ""]
        lines += _section(section.title, body)
    return "\n".join(lines)


def _author(ctx: AppContext) -> str:
    if ctx.runs_instance:
        return "владелец"
    from planner.services.access import who

    row = ctx.access.users.get(ctx.owner.id) if ctx.access is not None and ctx.owner.id is not None else None
    return who(row) if row is not None else "гость"


def card(ctx: AppContext, n: int, complaint: Complaint, now: datetime) -> str:
    """At most 10 lines: who (his id only here), when, the version and the start of the complaint."""
    lines = [f"🐞 <b>Тикет {n}</b> · {_author(ctx)} · id {ctx.owner.id} · {log_tag(ctx.owner.id)}",
             f"{now.strftime('%d.%m %H:%M')} · {escape(_version(ctx))}",
             escape(clip(complaint.text, CARD_CHARS, squash=True))]
    if complaint.quoted:
        lines.append("↩️ на сообщение бота: " + escape(clip(complaint.quoted, 120, squash=True)))
    return "\n".join(lines)


async def daily_cap(ctx: AppContext, main: AppContext) -> int | None:
    """His tickets a day: DAILY, DAILY_OPEN while the owner's access_open is on; None for the owner."""
    if ctx.runs_instance:
        return None
    return DAILY_OPEN if await main.kv.get("access_open") else DAILY


async def write(ctx: AppContext, complaint: Complaint, *, only: bool = False) -> tuple[int, Path] | None:
    """His complaint as the file tickets/<N>.md in his folder: its number and path, or None past his daily cap."""
    complaint.text = redact(complaint.text)  # cards and codes, as before the model
    main = _main(ctx)
    now = ctx.clock.now()
    folder = ctx.path(FOLDER)
    cap = await daily_cap(ctx, main)
    async with _lock(main):
        if cap is not None and folder.exists() and _opened_today(folder, now.date().isoformat()) >= cap:
            log.info("%s: ticket refused, daily cap", log_tag(ctx.owner.id))
            return None
        n = int(await main.kv.get(NEXT) or 0) + 1
        await main.kv.set(NEXT, n)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{n}.md"
        path.write_text(await render(ctx, n, complaint, now, only=only), encoding="utf-8")
    log.info("%s: ticket %d filed", log_tag(ctx.owner.id), n)
    if not ctx.runs_instance:  # its file goes to the owner: a row of his «Кто заглядывал»
        from planner.services import access_log

        await access_log.ticket_sent(ctx, n)
    return n, path


async def file(ctx: AppContext, complaint: Complaint, *, only: bool = False) -> str:
    """His complaint as a ticket: the file in his folder, the card to the owner (now, or after his quiet hours).
    Returns the line he is answered with."""
    written = await write(ctx, complaint, only=only)
    if written is None:
        return ENOUGH_OPEN if await daily_cap(ctx, _main(ctx)) == DAILY_OPEN else ENOUGH
    n, path = written
    main = _main(ctx)
    entry = {"path": str(path), "card": card(ctx, n, complaint, ctx.clock.now()), "n": n}
    if await _quiet(main):
        await _hold(main, entry)
        return HELD.format(n=n)
    await flush(main)  # an earlier held one first
    if not await _deliver(main, entry):
        await _hold(main, entry, soon=True)
        return LATER.format(n=n)
    return SENT.format(n=n)


# --- a person's preview: nothing leaves before his button ---

def preview_buttons() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Отправить", callback_data=SEND),
                                                  InlineKeyboardButton(text="Только жалобу", callback_data=ONLY)]])


async def hold_back(ctx: AppContext, chat_id: int, msg_id: int, complaint: Complaint) -> None:
    """The complaint waits in his own base under the preview's message, so the button works after a restart too."""
    payload = {"text": redact(complaint.text), "quoted": complaint.quoted, "photos": complaint.photos}
    await ctx.pending.add(chat_id, msg_id, HELD_BACK, payload=payload)


async def take_back(ctx: AppContext, chat_id: int, msg_id: int) -> Complaint | None:
    """The complaint under that preview, once: a second tap, or one after it was cleaned away, gets None."""
    async with _lock(_main(ctx)):
        pending = await ctx.pending.get(chat_id, msg_id)
        if pending is None or pending.kind != HELD_BACK:
            return None
        await ctx.pending.delete(pending.id)
    return Complaint(**pending.payload)


async def submit(ctx: AppContext, complaint: Complaint, *, chat_id: int, thread_id: int | None,
                 reply_to: int) -> None:
    """His complaint, as a reply: the owner's is filed at once; another person gets the preview first."""
    if ctx.runs_instance:
        await ctx.tg.send(await file(ctx, complaint), chat_id=chat_id, thread_id=thread_id, reply_to=reply_to)
        return
    shown = await ctx.tg.send(preview(complaint), chat_id=chat_id, thread_id=thread_id, reply_to=reply_to,
                              kb=preview_buttons())
    await hold_back(ctx, chat_id, shown, complaint)


async def _quiet(main: AppContext) -> bool:
    return in_quiet_hours(main.clock.now(), await main.kv.get("quiet_hours"))


async def _deliver(main: AppContext, entry: dict[str, Any]) -> bool:
    """The card and its file to the owner (ping_owner: his private chat, else «бот»). False when it did not go."""
    path = Path(entry["path"])
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except OSError:
        return True  # the file is gone (he forgot himself): nothing to send, nothing to keep
    n = entry["n"]

    async def attach(chat_id: int | None, thread_id: int | None) -> None:
        await main.tg.send_document(data, f"ticket-{n}.md", chat_id=chat_id, thread_id=thread_id)

    try:
        await ping_owner(main, entry["card"], who="ticket", then=attach, kb=buttons(n))
    except Exception as exc:  # noqa: BLE001 - held for the next try; the text is logged nowhere
        log.warning("ticket %d: the card did not reach the owner (%s)", n, type(exc).__name__)
        return False
    return True


async def _hold(main: AppContext, entry: dict[str, Any], *, soon: bool = False) -> None:
    async with _lock(main):  # not while flush rewrites the list
        waiting = list(await main.kv.get(WAITING) or [])
        waiting.append(entry)
        await main.kv.set(WAITING, waiting)
    _arm(main, soon=soon)


def _arm(main: AppContext, *, soon: bool = False) -> None:
    """A one-off job when his quiet hours end, or RETRY from now (soon: a send that failed outside them); the access
    job at 10:00 is the backstop (a restart drops this one)."""
    sched = getattr(main.scheduler, "sched", None) if main.scheduler is not None else None
    spec = main.kv.seen.get("quiet_hours")
    if sched is None or (not soon and not isinstance(spec, str)):
        return
    now = main.clock.now()
    if soon or not isinstance(spec, str):
        end = now + RETRY
    else:
        until = hhmm(spec.split("-")[1])
        end = now.replace(hour=until.hour, minute=until.minute, second=5, microsecond=0)
        if end <= now:
            end += timedelta(days=1)
    try:
        sched.add_job(flush, "date", run_date=end, args=[main], id=TIMER, replace_existing=True)
    except Exception as exc:  # noqa: BLE001 - the 10:00 backstop still sends them
        log.warning("tickets: the timer was not set (%s)", type(exc).__name__)


async def flush(main: AppContext) -> int:
    """The held cards, oldest first, unless his quiet hours still run; a card that fails again stays. Returns how
    many went."""
    async with _lock(main):
        waiting = list(await main.kv.get(WAITING) or [])
        if not waiting or await _quiet(main):
            return 0
        left, sent = [], 0
        for entry in waiting:
            if await _deliver(main, entry):
                sent += 1
            else:
                left.append(entry)
        await main.kv.set(WAITING, left or None)
    if left:  # Telegram refused again, outside the quiet hours: once more in RETRY
        _arm(main, soon=True)
    return sent


async def handle_pending(ctx: AppContext, pending: PendingInput, msg: IncomingMessage) -> None:
    """His answer to ASK (a bare /bug): that text is the complaint."""
    await ctx.pending.delete(pending.id)
    await submit(ctx, Complaint(msg.text or NO_TEXT), chat_id=msg.chat_id, thread_id=msg.thread_id,
                 reply_to=msg.msg_id)


def buttons(n: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Ответить", callback_data=f"{ANSWER}{n}"),
        InlineKeyboardButton(text="Закрыть", callback_data=f"{CLOSE}{n}"),
        InlineKeyboardButton(text="Молча", callback_data=f"{QUIET}{n}")]])


# --- the file's header and the folders ---

def head(path: Path) -> dict[str, str]:
    """The «key: value» lines between the two «---» of the ticket file; {} when it is not readable."""
    try:
        lines = path.read_text(encoding="utf-8").split("\n")
    except OSError:
        return {}
    out: dict[str, str] = {}
    for line in lines[1:]:
        if line == "---":
            break
        key, _, value = line.partition(":")
        out[key.strip()] = value.strip()
    return out


def _set_head(path: Path, **values: str) -> None:
    lines = path.read_text(encoding="utf-8").split("\n")
    end = lines.index("---", 1) if "---" in lines[1:] else 0
    for i in range(1, end):
        key = lines[i].partition(":")[0].strip()
        if key in values:
            lines[i] = f"{key}: {values[key]}".rstrip()
    path.write_text("\n".join(lines), encoding="utf-8")


def complaint_start(path: Path) -> str:
    """The first words of the complaint, one line (for /tickets)."""
    try:
        lines = path.read_text(encoding="utf-8").split("\n")
        text = lines[lines.index("## Жалоба") + 1]
    except (OSError, ValueError, IndexError):
        return ""
    return clip(text, 60, squash=True)


def folders(main: AppContext) -> list[tuple[int | None, Path]]:
    """Every person's tickets folder that exists: data/users/<id>/tickets, the owner's too."""
    users = Path(main.settings.data_dir) / USERS
    found: dict[Path, int | None] = {}
    try:
        for d in sorted(users.glob(f"*/{FOLDER}")):
            found[d] = int(d.parent.name) if d.parent.name.isdigit() else None
    except OSError:
        pass
    own = main.path(FOLDER)
    if own not in found and own.is_dir():
        found[own] = main.owner.id
    return [(uid, d) for d, uid in found.items()]


def find(main: AppContext, n: int) -> tuple[int | None, Path] | None:
    for uid, folder in folders(main):
        path = folder / f"{n}.md"
        if path.is_file():
            return uid, path
    return None


def open_tickets(main: AppContext, only: Path | None = None) -> list[tuple[int, Path]]:
    """(number, file) of every ticket not closed, oldest first; `only`: one folder (a guest's own)."""
    rows: list[tuple[int, Path]] = []
    for folder in [only] if only is not None else [f for _, f in folders(main)]:
        for path in folder.glob("*.md"):
            if path.stem.isdigit() and head(path).get("state") != "closed":
                rows.append((int(path.stem), path))
    return sorted(rows)


def listing(main: AppContext, ctx: AppContext) -> str:
    """/tickets: the owner sees every open one, a guest only his own (his own folder, nobody else's)."""
    rows = open_tickets(main) if ctx.runs_instance else open_tickets(main, ctx.path(FOLDER))
    if not rows:
        return NONE_OPEN
    lines = []
    for n, path in rows:
        h = head(path)
        opened = h.get("opened", "")
        try:
            day = datetime.strptime(opened, "%Y-%m-%d %H:%M").strftime("%d.%m")
        except ValueError:
            day = opened
        mark = "" if h.get("state") == "open" else f" · {h.get('state')}"
        lines.append(f"{n} · {h.get('author', '?')} · {day} · {escape(complaint_start(path))}{mark}")
    return "\n".join(lines)


# --- closing ---

def mark_fixed(main: AppContext, n: int, version: str) -> bool:
    """A deploy brought the fix of ticket n: state fixed, fixed_in. False when there is no such ticket (its person
    forgot himself) or it is not open any more (the owner closed it); nothing is said about either."""
    found = find(main, n)
    if found is None or head(found[1]).get("state") != "open":
        return False
    try:
        _set_head(found[1], state="fixed", fixed_in=version)
    except OSError:
        return False
    return True


def _author_ctx(main: AppContext, uid: int | None) -> AppContext | None:
    """The person's own context, None for the owner (he reads the deploy line himself), a stranger or a removed one."""
    if uid is None or main.owner.is_owner(uid) or main.tenants is None:
        return None
    return main.tenants.person(uid)


async def tell_authors(main: AppContext) -> int:
    """Each fixed ticket's author hears «Починил …» once, in his own quiet hours not before the morning; then the
    ticket is closed. The owner as the author, or a person gone: closed without a word. Returns how many were told."""
    told = 0
    for uid, folder in folders(main):
        for path in sorted(folder.glob("*.md")):
            h = head(path)
            if h.get("state") != "fixed" or not path.stem.isdigit():
                continue
            ctx = _author_ctx(main, uid)
            if ctx is not None:
                line = FIXED_LINE.format(n=path.stem, version=escape(h.get("fixed_in") or "?"))
                try:
                    if await ctx.notifier.send_silent("ticket_fixed", line, topic="bot") is None:
                        continue  # his quiet hours: the morning
                except TelegramAPIError as exc:  # refused for good: not asked again every run
                    log.warning("ticket %s: the author was not told (%s)", path.stem, type(exc).__name__)
                except Exception as exc:  # noqa: BLE001 - a network error: the next run tries again
                    log.warning("ticket %s: the author was not told (%s)", path.stem, type(exc).__name__)
                    continue
                else:
                    told += 1
            try:
                _set_head(path, state="closed")
            except OSError:
                pass
    return told


async def to_author(main: AppContext, n: int, text: str) -> bool:
    """The owner's words to the author of ticket n, in the author's private chat only. False: nobody to tell."""
    found = find(main, n)
    ctx = _author_ctx(main, found[0]) if found is not None else None
    chat = ctx.owner.dm_chat if ctx is not None else None
    if ctx is None or not chat:
        return False
    await ctx.tg.send(text, chat_id=chat)
    return True


async def close(main: AppContext, n: int, *, tell: bool) -> bool:
    """The owner closes ticket n; `tell`: the author is told he looked. False: no such ticket."""
    found = find(main, n)
    if found is None:
        return False
    if tell:
        await to_author(main, n, SEEN_LINE.format(n=n))
    try:
        _set_head(found[1], state="closed")
    except OSError:
        return False
    return True


async def ask_reply(ctx: AppContext, n: int, chat_id: int, thread_id: int | None) -> None:
    """«Ответить»: the next message that answers this prompt goes to the author (pending_inputs, kind REPLY)."""
    prompt = await ctx.tg.send(ASK_REPLY.format(n=n), chat_id=chat_id, thread_id=thread_id,
                               kb=ForceReply(selective=True))
    await ctx.pending.add(chat_id, prompt, REPLY, payload={"n": n})


async def handle_reply(ctx: AppContext, pending: PendingInput, msg: IncomingMessage) -> None:
    n = int(pending.payload.get("n", 0))
    await ctx.pending.delete(pending.id)
    sent = await to_author(_main(ctx), n, f"Владелец ответил на тикет {n}:\n{escape(msg.text)}")
    await ctx.tg.send(REPLIED if sent else GONE, chat_id=msg.chat_id, thread_id=msg.thread_id, reply_to=msg.msg_id)
