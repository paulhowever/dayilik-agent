"""«Кто заглядывал»: each look of the owner's side into a person's data is a row
of his own base — who (the owner or a maintainer), when, what kind (his ticket's file, his base, a backup), the
reason and the ticket number. Never a text of his. A ticket is written here when its file leaves for the owner
(services/tickets); a look by hand goes through deploy/peek.sh, which writes the row, and the bot tells him the line
outside his quiet hours (tell). The owner's base has no such list: only another person's is shown."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from planner.storage import log_tag

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.db import Database

log = logging.getLogger(__name__)

DAYS = 90  # what /memory and the Mini App show
WHO = {"owner": "владелец открыл", "maintainer": "сопровождающий по просьбе владельца открыл"}
WHAT = {"base": "твою базу", "backup": "копию твоей базы"}
TITLE = "Кто заглядывал"


async def record(db: Database, at: datetime, *, who: str, what: str, why: str = "", ticket: int | None = None,
                 told: bool = False) -> None:
    await db.execute("INSERT INTO access_log (at, who, what, why, ticket, told) VALUES (?, ?, ?, ?, ?, ?)",
                     (at.isoformat(), who, what, why, ticket, int(told)))


async def ticket_sent(ctx: AppContext, n: int) -> None:
    """His ticket's file leaves for the owner: he pressed the button himself, so he is not told again."""
    await record(ctx.db, ctx.clock.now(), who="owner", what="ticket", ticket=n, told=True)
    log.info("%s: access_log ticket %d", log_tag(ctx.owner.id), n)


async def recent(ctx: AppContext, days: int = DAYS) -> list[Any]:
    since = (ctx.clock.now() - timedelta(days=days)).isoformat()
    return await ctx.db.fetchall("SELECT * FROM access_log WHERE at >= ? ORDER BY at DESC, id DESC", (since,))


def _day(at: str) -> str:
    try:
        return f"{date.fromisoformat(at[:10]):%d.%m}"
    except ValueError:
        return ""


def _deed(row: Any) -> str:
    if row["what"] == "ticket":
        return f"тикет {row['ticket']}: файл ушёл владельцу"
    text = f"{WHO.get(row['who'], row['who'])} {WHAT.get(row['what'], row['what'])}"
    if row["why"]:
        text += f": {row['why']}"
    if row["ticket"]:
        text += f" (тикет {row['ticket']})"
    return text


def line(row: Any) -> str:
    """One row as he reads it (plain text: the caller escapes for HTML)."""
    return f"{_day(row['at'])} — {_deed(row)}"


async def lines(ctx: AppContext) -> list[str]:
    return [line(r) for r in await recent(ctx)]


async def summary(ctx: AppContext) -> str:
    """/memory's line (HTML): «за 90 дней: 2 раза, последний — 03.12, тикет 12», or nobody."""
    rows = await recent(ctx)
    if not rows:
        return f"👀 <b>{TITLE}</b> за {DAYS} дней: никто."
    word = "раз" if len(rows) % 10 not in (2, 3, 4) or len(rows) % 100 in (12, 13, 14) else "раза"
    return (f"👀 <b>{TITLE}</b> за {DAYS} дней: {len(rows)} {word}, последний — {escape(line(rows[0]))}."
            "\n<i>Список — в «Памяти» мини-приложения.</i>")


async def tell(ctx: AppContext) -> int:
    """The looks he was not told about yet (deploy/peek.sh writes them with told = 0): one silent line with each
    reason, outside his quiet hours (send_silent: None then, the next run tries again). Returns how many."""
    rows = await ctx.db.fetchall("SELECT * FROM access_log WHERE told = 0 ORDER BY at, id")
    if not rows:
        return 0
    text = "\n".join(escape(_deed(r)[:1].upper() + _deed(r)[1:]) + "." for r in rows)
    if await ctx.notifier.send_silent("access_log", text + "\nСписок — /memory.", topic="bot") is None:
        return 0
    await ctx.db.execute(f"UPDATE access_log SET told = 1 WHERE id IN ({','.join('?' * len(rows))})",
                         [r["id"] for r in rows])
    log.info("%s: told of %d looks", log_tag(ctx.owner.id), len(rows))
    return len(rows)


async def tell_all(main: AppContext) -> int:
    """Every other person's untold looks at once (the hourly job runs tell per person: scheduler core.looks)."""
    told = 0
    for ctx in main.tenants.contexts()[1:] if main.tenants is not None else []:
        try:
            told += await tell(ctx)
        except Exception as exc:  # noqa: BLE001 - one person's failure leaves the others; the next run retries
            log.warning("%s: looks not told (%s)", log_tag(ctx.owner.id), type(exc).__name__)
    return told
