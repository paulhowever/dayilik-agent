
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from planner.storage import log_tag

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.access import Access

log = logging.getLogger("planner.services.access")

ENTRY = "state:entry_msgs"  # {kind: msg_id}: «welcome», «start»


async def drop(acc: Access, uid: int, msg_id: int) -> None:
    try:
        await acc.main.tg.delete(msg_id, chat_id=uid)
    except Exception as exc:  # noqa: BLE001 - a try: older than 48 hours, gone, he blocked the bot
        log.debug("entry message %s of %s not deleted (%s)", msg_id, log_tag(uid), type(exc).__name__)


async def replace(acc: Access, ctx: AppContext, kind: str, msg_id: int | None) -> None:
    """His new message of this kind is out: the one before it goes."""
    uid = ctx.owner.id
    if uid is None or msg_id is None:
        return
    found = dict(await ctx.kv.get(ENTRY) or {})
    old = found.get(kind)
    await ctx.kv.set(ENTRY, {**found, kind: msg_id})
    if old and old != msg_id:
        await drop(acc, uid, int(old))


async def clear(acc: Access, ctx: AppContext, kind: str) -> None:
    uid = ctx.owner.id
    found = dict(await ctx.kv.get(ENTRY) or {})
    old = found.pop(kind, None)
    if uid is None or old is None:
        return
    await ctx.kv.set(ENTRY, found)
    await drop(acc, uid, int(old))


async def request_sent(acc: Access, uid: int, msg_id: int | None) -> None:
    """«Заявка ушла» or its repeat is out: the one before it goes."""
    if msg_id is None:
        return
    old = await acc.repo.request_line(uid)
    await acc.repo.set_request_line(uid, msg_id)
    if old and old != msg_id:
        await drop(acc, uid, old)


async def consent_sent(acc: Access, uid: int, msg_id: int | None) -> None:
    if msg_id is not None:
        await acc.repo.set_request_line(uid, msg_id)


async def request_done(acc: Access, uid: int) -> None:
    """The owner decided (the consent or the refusal is out): the request line goes."""
    old = await acc.repo.take_request_line(uid)
    if old is not None:
        await drop(acc, uid, old)
