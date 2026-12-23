"""What the night's deploy changed, told to the owner: one silent message in the «бот» topic.

deploy/autoupdate.sh appends to data/.changes_pending after each deploy: «version V», then one «- phrase» per
deployed commit with a «Владельцу:» line (the author's own words, as plain as for a beginner), then «tech N» for the
commits he will not notice. The bot reads it at start and every 5 minutes (scheduler core.changes), outside the
quiet hours only (the deploy runs at night: the line waits for the morning), sends it and removes the file. Two
deploys before he heard of the first make one message. The text is the commits', not a model's retelling.
"""

from __future__ import annotations

import logging
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from planner.services import announce, tickets
from planner.text.ru import plural

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

PENDING = ".changes_pending"
SENDING = ".changes_sending"  # the file taken for sending: what is left of it after a crash was already told


def pending_path(ctx: AppContext) -> Path:
    return Path(ctx.settings.data_dir) / PENDING


def render(text: str) -> str | None:
    """The message for the file's content; None when there is nothing to say (an empty or unreadable file)."""
    phrases: list[str] = []
    tech = 0
    version = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("- ") and line[2:].strip():
            phrase = line[2:].strip()
            if phrase not in phrases:
                phrases.append(phrase)
        elif line.startswith("tech "):
            tech += int(line[5:]) if line[5:].strip().isdigit() else 0
        elif line.startswith("version "):
            version = line[8:].strip() or version
    if version is None and not phrases and not tech:
        return None
    if not phrases:
        lines = ["Обновился: только внутренние правки, для тебя ничего не поменялось."]
    else:
        lines = ["Обновился. Что поменялось:", *(f"• {escape(p, quote=False)}" for p in phrases)]
        if tech:
            word = plural(tech, "техническая правка", "технические правки", "технических правок")
            lines.append(f"И ещё {tech} {word} — их не видно.")
    if version:
        lines.append(f"<i>Версия {escape(version, quote=False)}.</i>")
    return "\n".join(lines)


async def announce_changes(ctx: AppContext) -> bool:
    """The owner's line (_announce), then the fixed tickets' authors: each hears his own line, in his own quiet hours
    not before the morning (the ticket's file says what is told: services/tickets); then the guests' news
    (services/announce)."""
    sent = await _announce(ctx)
    await tickets.tell_authors(ctx)
    await announce.tell_people(ctx)  # the guests' short news, only when a deploy brought a file for them
    return sent


def ticket_fixes(text: str) -> list[tuple[int, str]]:
    """(ticket number, version) for each «ticket N» line; the version is the last «version V» line above it."""
    out: list[tuple[int, str]] = []
    version = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("version "):
            version = line[8:].strip()
        elif line.startswith("ticket ") and line[7:].strip().isdigit():
            out.append((int(line[7:]), version))
    return out


async def _announce(ctx: AppContext) -> bool:
    """Send the pending line, if any, and remove the file. True when a message went out.

    The file is renamed before the send: a crash (or a failed removal) after it leaves .changes_sending, which the
    next run only removes, never sends again. Better a line lost in a crash than told twice.
    """
    path = pending_path(ctx)
    sending = path.with_name(SENDING)
    if sending.exists():
        _remove(sending)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError) as exc:
        log.warning("changes: %s not read: %s", PENDING, type(exc).__name__)
        return False
    for n, version in ticket_fixes(text):  # before the send: the quiet hours keep the file, the marks are idempotent
        tickets.mark_fixed(ctx, n, version)
    message = render(text)
    if message is None:
        _remove(path)
        return False
    try:
        path.replace(sending)
    except OSError as exc:
        log.warning("changes: %s not taken for sending: %s", PENDING, type(exc).__name__)
        return False
    try:
        msg_id = await ctx.notifier.send_silent("deploy", message, topic="bot")
    except (TelegramBadRequest, TelegramForbiddenError) as exc:  # a broken line must not come back every 5 min
        log.warning("changes: the line was refused: %s", type(exc).__name__)
        msg_id = 0
    except BaseException:
        _give_back(sending, path)  # not sent (a network error): the next run tries again
        raise
    if msg_id is None:
        _give_back(sending, path)  # the quiet hours: the file waits for the morning
        return False
    _remove(sending)
    return bool(msg_id)


def _give_back(sending: Path, path: Path) -> None:
    try:
        if path.exists():  # a deploy appended a new file meanwhile: keep both, the older goes first
            path.write_text(sending.read_text(encoding="utf-8") + path.read_text(encoding="utf-8"), encoding="utf-8")
            sending.unlink(missing_ok=True)
        else:
            sending.replace(path)
    except OSError as exc:
        log.warning("changes: %s not given back: %s", PENDING, type(exc).__name__)


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("changes: %s not removed: %s", path.name, type(exc).__name__)
