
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
    if msg_id is None:
        return
    old = await acc.repo.request_line(uid)
    await acc.repo.set_request_line(uid, msg_id)
    if old and old != msg_id:
        await drop(acc, uid, old)


async def invite(acc: Access, uid: int) -> None:
    from planner.services.access import (
        CONSENT, HERE_TEXT, HERE, LET_IN, LET_IN_NO_APP, LETIN, consent_kb, kb)
    from planner.webapp import menu

    found = dict(await acc.main.kv.get(LETIN) or {})
    if await acc.repo.request_line(uid) is not None and str(uid) not in found:  # he chose the chat: the terms stay
        await consent_sent(acc, uid, await acc._tell(uid, CONSENT, markup=consent_kb()))
        return
    url = await menu.current_url(acc.main.settings)
    markup = menu.open_markup(url, here=True) if url else kb([(HERE_TEXT, HERE)])
    msg_id = await acc._tell(uid, LET_IN if url else LET_IN_NO_APP, markup=markup)
    if msg_id is None and url:  # Telegram may refuse the button (non-https address): the words still go
        log.info("let-in for %s not sent with the button, sending it without", log_tag(uid))
        markup = kb([(HERE_TEXT, HERE)])
        msg_id = await acc._tell(uid, LET_IN, markup=markup)
    await consent_sent(acc, uid, msg_id)
    if msg_id is not None:
        await acc.main.kv.set(LETIN, {**found, str(uid): msg_id})
        menu.remember(acc.main, uid, msg_id, markup)


async def invite_open(acc: Access, uid: int) -> int | None:
    """The id of his «пустили» message while it carries the invitation (not the terms), else None."""
    from planner.services.access import LETIN

    found = await acc.main.kv.get(LETIN) or {}
    msg = found.get(str(uid))
    return msg if msg is not None and msg == await acc.repo.request_line(uid) else None


async def invite_closed(acc: Access, uid: int) -> None:
    from planner.services.access import LETIN

    found = dict(await acc.main.kv.get(LETIN) or {})
    if found.pop(str(uid), None) is not None:
        await acc.main.kv.set(LETIN, found)


async def request_done(acc: Access, uid: int) -> None:
    """The owner decided (the consent or the refusal is out): the request line goes."""
    old = await acc.repo.take_request_line(uid)
    if old is not None:
        await drop(acc, uid, old)
