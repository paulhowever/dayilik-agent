
from __future__ import annotations

import logging
import re
from datetime import datetime
from html import escape
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.services.access import Access

log = logging.getLogger("planner.services.access")

HOW = "Так: /allow @ник или /allow id — пущу его сразу после /start. /disallow @ник — убрать."
EMPTY = "Белый список пуст. " + HOW
HEAD = "Белый список:"
NICK = re.compile(r"[a-z][a-z0-9_]{3,31}")  # Telegram's: 5–32 characters, a letter first; a little looser here


def norm(arg: str) -> str | None:
    """A nick (lowercase, no @) or an id as the table keeps it; None for anything else."""
    word = arg.strip().removeprefix("@").lower()
    if word.isdigit() and int(word) > 0:
        return str(int(word))
    return word if NICK.fullmatch(word) else None


def shown(who: str) -> str:
    return who if who.isdigit() else f"@{who}"


async def allow(acc: Access, arg: str) -> str:
    if not arg.strip():
        return await listing(acc)
    who = norm(arg)
    if who is None:
        return HOW
    await acc.repo.allow(who, acc.now())
    log.info("whitelist entry added")
    return f"Добавил {shown(who)}: после /start пущу без заявки, согласие он примет сам."


async def disallow(acc: Access, arg: str) -> str:
    who = norm(arg)
    if who is None:
        return HOW
    if await acc.repo.disallow(who):
        return f"Убрал {shown(who)}."
    used = any(e.who == who for e in await acc.repo.allowed())
    return f"{shown(who)} уже зашёл: запись остаётся." if used else f"{shown(who)} в списке нет."


async def listing(acc: Access) -> str:
    entries = await acc.repo.allowed()
    if not entries:
        return EMPTY
    lines = [HEAD]
    for e in entries:
        if e.used_by is None:
            lines.append(f"• {shown(e.who)} — ждёт")
            continue
        user = acc.users.get(e.used_by)
        name = escape(user.name) if user is not None and user.name else str(e.used_by)
        day = f" ({datetime.fromisoformat(e.used_at):%d.%m})" if e.used_at else ""
        lines.append(f"• {shown(e.who)} — зашёл {name}{day}")
    return "\n".join(lines)

