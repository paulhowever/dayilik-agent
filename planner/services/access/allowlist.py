"""The owner's whitelist: /allow @nick or an id, and that person's /start is let in at once, as if the owner
pressed «Пустить» (decisions.decide), with no card; he still agrees to the terms himself. An entry is used once and
bound to the uid that used it: Telegram nicks change hands. Not taken (the usual card instead): no place left, a row
already there (turned away, revoked), a used entry, a nick entry and no nick. Open entry stays closed: only the
people the owner names."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from html import escape
from typing import TYPE_CHECKING, Any

from planner.storage import log_tag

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


async def match(acc: Access, user: Any) -> str | None:
    """His unused entry: by his id first, then by his nick; None when he has none."""
    nick = (getattr(user, "username", None) or "").lower()
    found = {e.who for e in await acc.repo.allowed() if e.used_by is None}
    for who in (str(user.id), nick):
        if who and who in found:
            return who
    return None


async def let_in(acc: Access, user: Any) -> bool:
    """A stranger with no row and an unused entry: his request and the owner's «Пустить» in one go, the entry bound
    to him. False (nothing changed but maybe a pending row): the caller goes on with the usual card."""
    uid = user.id
    who = await match(acc, user)
    if who is None or await acc.places_left() <= 0:
        return False
    acc.users[uid] = await acc.repo.request(uid, getattr(user, "full_name", "") or "",
                                            getattr(user, "username", None), acc.now())
    line, _ = await acc._decide(uid, "ok")
    if line is None:  # the last place went meanwhile: he waits as anyone
        return False
    await acc.repo.use_allowed(who, uid, acc.now())
    log.info("access granted to %s by the whitelist", log_tag(uid))
    from planner.services.access import who as named

    try:  # through the notifier: his quiet hours hold it in the outbox
        await acc.main.notifier.send("access", f"{named(acc.users[uid])} зашёл по белому списку", topic="bot")
    except Exception:  # noqa: BLE001 - a bonus line; /allow shows who came
        log.warning("the whitelist line was not sent to the owner")
    return True
