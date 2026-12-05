"""A person's lifetime after he is in: his own /forget and /export (also while revoked), last_seen, and the daily
job (revoked folders past 30 days, the inactivity warning and cleanup, the turned-away requests)."""

from __future__ import annotations

import io
import logging
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from planner.services.access import (
    DAILY_MAX,
    DROPPED,
    EXPORT_FAILED,
    FORGET_ASK,
    FORGOTTEN,
    FORGOTTEN_REVOKED,
    INACTIVE_DAYS,
    INACTIVE_GONE,
    INACTIVE_WARNING,
    KEEP_DAYS,
    NOT_WIPED,
    OPEN_MAX,
    WARN_BEFORE,
    _iso,
    kb,
)
from planner.repo.items import export_rows
from planner.services import people_stats
from planner.storage import DB_NAME, log_tag

if TYPE_CHECKING:
    from planner.services.access import Access

log = logging.getLogger("planner.services.access")


PLAN_MD = "plan.md"
_SECTIONS = (("Открытое", ("active", "proposed")), ("Сделано", ("done",)))


def plan_markdown(base: Path, tz: ZoneInfo) -> str:
    """His items as text: the open ones with their dates first, then the done ones; dropped: none."""
    with closing(sqlite3.connect(base)) as con:
        rows = export_rows(con)
    out = ["# Мой план", ""]
    for head, statuses in _SECTIONS:
        lines = []
        for title, topic, start_at, all_day, status in rows:
            if status not in statuses:
                continue
            when = ""
            if start_at:
                at = datetime.fromisoformat(start_at).astimezone(tz)
                when = f"{at:%d.%m.%Y}" if all_day else f"{at:%d.%m.%Y %H:%M}"
            lines.append(f"- {when + ' ' if when else ''}{' '.join(str(title).split())}"
                         + (f" · {topic}" if topic and topic != "summary" else ""))  # his plan itself: no label
        if lines:
            out += [f"## {head}", "", *lines, ""]
    return "\n".join(out)


def export_bytes(folder: Path, tz: ZoneInfo | None = None) -> bytes:
    """His folder as a zip: the base copied with SQLite's backup (safe while it is open), his plan as text next to
    it (plan.md), the other files as they are."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive, tempfile.TemporaryDirectory() as tmp:
        base = folder / DB_NAME
        if base.exists():
            copy = Path(tmp) / DB_NAME
            with closing(sqlite3.connect(base)) as src, closing(sqlite3.connect(copy)) as dest:
                src.backup(dest)
            archive.write(copy, DB_NAME)
            try:
                archive.writestr(PLAN_MD, plan_markdown(copy, tz or ZoneInfo("Europe/Moscow")))
            except sqlite3.Error as exc:  # a base without items yet: the archive is still his base
                log.warning("export: no plan.md (%s)", type(exc).__name__)
        for path in sorted(folder.rglob("*")):
            if path.is_file() and path.name not in (DB_NAME, f"{DB_NAME}-wal", f"{DB_NAME}-shm"):
                archive.write(path, path.relative_to(folder).as_posix())
    return out.getvalue()


async def forget(acc: Access, uid: int) -> None:
    await people_stats.note_gone(acc, uid)
    await acc.tenants.remove(uid)
    menu = acc.main.extras.get("webapp:menu")  # planner/webapp/menu.MENU: the Mini App button goes, as in revoke
    if menu is not None:
        await menu.reset(uid)
    if not await acc._wipe(uid):
        if uid in acc.users:  # out now; the daily job retries the folder tomorrow (revoked KEEP_DAYS ago),
            # decided by himself: once the folder is gone the row goes too, /start works again
            acc.users[uid] = await acc.repo.revoke(uid, uid, acc.now() - timedelta(days=KEEP_DAYS))
        await acc._tell(uid, NOT_WIPED)
        return
    await acc.repo.delete(uid)
    acc.users.pop(uid, None)
    log.info("%s forgot himself", log_tag(uid))
    await acc._tell(uid, FORGOTTEN)


async def revoked_exit(acc: Access, uid: int, command: str) -> None:
    if command == "/export":
        if acc._folder(uid).exists():
            await acc._send_export(uid)
        return
    await acc._tell(uid, FORGET_ASK, markup=kb([("Да, удалить всё", "acc:fg"), ("Нет", "acc:fgno")]))


async def revoked_forget(acc: Access, uid: int, yes: bool, msg_id: int | None) -> None:
    if msg_id is not None:
        try:
            await acc.main.tg.edit(msg_id, "удаляю…" if yes else "ничего не удаляю", chat_id=uid)
        except Exception:  # noqa: BLE001 - the old message is a bonus
            log.debug("forget question not edited")
    if not yes:
        return
    if not await acc._wipe(uid):  # still revoked: the daily job retries
        await acc._tell(uid, NOT_WIPED)
        return
    user = acc.users.get(uid)
    if user is not None and user.left_himself:  # his own exit, not a ban: the row goes, /start works as promised
        await acc.repo.delete(uid)
        acc.users.pop(uid, None)
        log.info("%s forgot himself (again)", log_tag(uid))
        await acc._tell(uid, FORGOTTEN)
        return
    acc.users[uid] = await acc.repo.purged(uid)
    log.info("revoked %s forgot himself", log_tag(uid))
    await acc._tell(uid, FORGOTTEN_REVOKED)


async def send_export(acc: Access, uid: int) -> None:
    try:
        data = await acc.export(uid)
        await acc.main.tg.send_document(data, "planner-export.zip", caption="твои данные", chat_id=uid)
    except Exception as exc:  # noqa: BLE001 - whatever broke, he hears one line; he blocked the bot: _tell logs that
        log.warning("export to %s failed (%s)", log_tag(uid), type(exc).__name__)
        await acc._tell(uid, EXPORT_FAILED)


async def seen(acc: Access, uid: int) -> None:
    today: date = acc.main.clock.today()
    if acc._seen.get(uid) == today:
        return
    acc._seen[uid] = today
    before = acc.users.get(uid)
    await acc.repo.seen(uid, acc.now())
    user = await acc.repo.get(uid)
    # no lock (his every update): a revoke or a decision during the awaits wrote its own row, keep that one
    if user is not None and acc.users.get(uid) is before:
        acc.users[uid] = user


async def daily(acc: Access) -> None:
    now = acc.now()
    for uid in list(acc.users):
        async with acc._lock(uid):  # «Разблокировать» or his /forget in the same second: his row as it is now
            await acc._daily_one(uid, now)
    raw = await acc.main.kv.get(DROPPED)
    if isinstance(raw, dict) and raw.get("day") != now.date().isoformat() and int(raw.get("n", 0)):
        await acc._owner_line(f"отброшено заявок {raw['day']}: {raw['n']} (лимит {OPEN_MAX} открытых "
                              f"и {DAILY_MAX} в день)")
        await acc.main.kv.set(DROPPED, None)


async def daily_one(acc: Access, uid: int, now: datetime) -> None:
    user = acc.users.get(uid)
    if user is None:
        return
    until = _iso(user.blocked_until)
    if user.status == "blocked" and not user.revoked_at and until is not None and until <= now:
        await acc.repo.delete(uid)  # a rejection that ran out: he may ask again anyway, /users stays short
        acc.users.pop(uid, None)
        return
    revoked = _iso(user.revoked_at)
    if revoked is not None:
        if now - revoked >= timedelta(days=KEEP_DAYS) and await acc._wipe(uid):  # failed: again tomorrow
            if user.left_himself:  # his own /forget whose wipe failed: not a ban, the row goes
                await acc.repo.delete(uid)
                acc.users.pop(uid, None)
                log.info("%s forgot himself (retried)", log_tag(uid))
                return
            acc.users[uid] = await acc.repo.purged(uid)  # the owner's ban stays a ban
            log.info("revoked %s: folder removed", log_tag(uid))
        return
    seen = _iso(user.last_seen)
    if not user.active or seen is None:
        return
    warned = _iso(user.warned_at)
    if warned is None and now - seen >= timedelta(days=INACTIVE_DAYS - WARN_BEFORE):
        await acc._tell(uid, INACTIVE_WARNING)
        await acc.repo.warned(uid, now)
        await acc._refresh(uid)
    elif warned is not None and now - seen >= timedelta(days=INACTIVE_DAYS) \
            and now - warned >= timedelta(days=WARN_BEFORE):
        await people_stats.note_gone(acc, uid)
        await acc.tenants.remove(uid)
        if await acc._wipe(uid):  # failed: his row stays, tried again tomorrow
            await acc.repo.delete(uid)
            acc.users.pop(uid, None)
            await acc._tell(uid, INACTIVE_GONE)
            await acc._owner_line(f"{escape(user.name) or uid}: 90 дней тишины, данные удалены")
