"""A stranger's way in: his /start becomes a request card for the owner, «Согласен» starts his planner; the throttle
and the limits on open and daily requests (planner/services/access/__init__.py holds the texts and the facade)."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from html import escape
from typing import TYPE_CHECKING, Any

from planner.repo.users import User
from planner.services.access import (
    AGREED,
    ALREADY,
    ASK_START,
    BROKEN,
    CLOSED,
    CONSENT,
    DAILY_MAX,
    DROPPED,
    OPEN_MAX,
    REQUEST_SENT,
    THROTTLE,
    kb,
    who,
)
from planner.storage import log_tag

if TYPE_CHECKING:
    from planner.services.access import Access

log = logging.getLogger("planner.services.access")


def throttled(acc: Access, uid: int) -> bool:
    now = time.monotonic()
    if now - acc._told.get(uid, -THROTTLE) < THROTTLE:
        return True
    acc._told[uid] = now
    return False


async def outsider(acc: Access, user: Any, text: str | None) -> None:
    uid = user.id
    if not acc.loaded:  # the table did not load: a ban may be in it, so no request and no write
        if not acc._throttled(uid):
            await acc._tell(uid, CLOSED)
        return
    now = acc.now()
    known = acc.users.get(uid)
    words = (text or "").split()
    command = words[0].split("@")[0] if words else ""
    if known is not None and known.revoked_at is not None and command in ("/export", "/forget"):
        await acc._revoked_exit(uid, command)  # the consent promised /forget; the 30 days keep his data
        return
    if known is not None and known.blocked_at(now):
        return  # rejected or forever: silence
    if known is not None and known.status == "approved":
        if known.consent_at is None:
            if not acc._throttled(uid):
                await acc._tell(uid, CONSENT, markup=kb([("Согласен", "acc:yes")]))
        elif not acc._throttled(uid):  # agreed, but his context did not start
            await acc._tell(uid, BROKEN)
        return
    if known is not None and known.status == "pending":
        if not acc._throttled(uid):
            await acc._tell(uid, ALREADY)
        return
    if command != "/start":
        if not acc._throttled(uid):
            await acc._tell(uid, ASK_START)
        return
    if not acc._room_for_request():
        await acc._dropped(now)
        if not acc._throttled(uid):
            await acc._tell(uid, CLOSED)
        return
    acc.users[uid] = await acc.repo.request(uid, getattr(user, "full_name", "") or "",
                                            getattr(user, "username", None), now)
    acc._told[uid] = time.monotonic()
    log.info("access request from %s", log_tag(uid))
    await acc._tell(uid, REQUEST_SENT)
    await acc._card(acc.users[uid])


async def consent(acc: Access, uid: int, data: str | None, msg_id: int | None) -> None:
    user = acc.users.get(uid)
    if data in ("acc:fg", "acc:fgno") and user is not None and user.revoked_at is not None:
        await acc._revoked_forget(uid, data == "acc:fg", msg_id)
        return
    if data != "acc:yes" or user is None or user.status != "approved" or user.consent_at is not None:
        return
    acc.users[uid] = await acc.repo.consent(uid, acc.now())
    log.info("%s agreed", log_tag(uid))
    if msg_id is not None:
        try:
            await acc.main.tg.edit(msg_id, await acc._named(AGREED), chat_id=uid)
        except Exception:  # noqa: BLE001 - the old message is a bonus
            log.debug("consent message not edited")
    ctx = await acc._start_or_report(uid)
    if ctx is None:
        await acc._tell(uid, BROKEN)
        return
    await acc._owner_line(f"✅ {who(acc.users[uid])} согласился и начал")
    await acc._welcome(ctx)


def room_for_request(acc: Access) -> bool:
    users = acc.users.values()
    if sum(1 for u in users if u.status == "pending") >= OPEN_MAX:
        return False
    clock = acc.main.clock
    today = clock.today()
    return sum(1 for u in users if datetime.fromisoformat(u.requested_at).astimezone(clock.tz).date() == today) \
        < DAILY_MAX


async def dropped(acc: Access, now: datetime) -> None:
    day = now.date().isoformat()
    raw = await acc.main.kv.get(DROPPED)
    n = int(raw.get("n", 0)) if isinstance(raw, dict) and raw.get("day") == day else 0
    await acc.main.kv.set(DROPPED, {"day": day, "n": n + 1})


async def card(acc: Access, user: User, *, note: str = "") -> None:
    in_group = None
    if acc.member is not None:
        try:
            in_group = await acc.member(user.user_id)
        except Exception:  # noqa: BLE001 - the line is a hint, the card goes anyway
            log.warning("getChatMember failed for %s", log_tag(user.user_id))
    group = {True: "да", False: "нет", None: "не проверить"}[in_group]
    text = (f"🙋 Заявка в планер: {who(user)}\nid <code>{user.user_id}</code> · в беседе группы: {group}"
            + (f"\n<i>{escape(note)}</i>" if note else ""))
    let_in = ("Пустить", f"acc:ok:{user.user_id}") if await acc.places_left() > 0 \
        else ("мест нет", f"acc:full:{user.user_id}")
    markup = kb([let_in, ("Отклонить", f"acc:no:{user.user_id}")], [("🚫 Навсегда", f"acc:ban:{user.user_id}")])
    try:
        msg = await acc.main.tg.send(text, chat_id=acc.main.owner.dm_chat, kb=markup)
    except Exception:  # noqa: BLE001 - he never pressed Start in his own DM: the «бот» topic
        log.warning("request card: the owner's DM failed, using the bot topic")
        msg = await acc.main.tg.send(text, thread_id=await acc.main.bot_thread(), kb=markup)
    await acc.repo.set_card(user.user_id, msg)
