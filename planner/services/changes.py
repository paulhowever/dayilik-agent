
from __future__ import annotations

import logging
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from planner.text.ru import plural

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

PENDING = ".changes_pending"
_told: dict[str, str] = {}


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
    path = pending_path(ctx)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError) as exc:
        log.warning("changes: %s not read: %s", PENDING, type(exc).__name__)
        return False
    message = render(text)
    sent = False
    if message is not None and _told.get(str(path)) != text:
        try:
            msg_id = await ctx.notifier.send_silent("deploy", message, topic="bot")
        except (TelegramBadRequest, TelegramForbiddenError) as exc:  # a broken line must not come back every 5 min
            log.warning("changes: the line was refused: %s", type(exc).__name__)
            msg_id = 0
        if msg_id is None:
            return False  # the quiet hours: the file waits for the morning
        sent = bool(msg_id)
    try:
        path.unlink(missing_ok=True)
        _told.pop(str(path), None)
    except OSError as exc:
        log.warning("changes: %s not removed: %s", PENDING, type(exc).__name__)
        _told[str(path)] = text
    return sent
