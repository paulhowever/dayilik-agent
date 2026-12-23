"""A stranger's way in: his /start becomes a request card for the owner, «Согласен» starts his planner; the throttle
and the limits on open and daily requests (planner/services/access/__init__.py holds the texts and the facade)."""

from __future__ import annotations

import logging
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
    CONSENT_FULL,
    HERE,
    MORE,
    TERMS,
    TERMS_SEEN,
    consent_kb,
    DAILY_MAX,
    DROPPED,
    OPEN_MAX,
    REQUEST_SENT,
    THROTTLE,
    kb,
    who,
)
from planner.services import people_stats
from planner.services.access import allowlist, entry
from planner.storage import log_tag

if TYPE_CHECKING:
    from planner.services.access import Access

log = logging.getLogger("planner.services.access")


def throttled(acc: Access, uid: int) -> bool:
    now = acc.monotonic()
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
                await entry.invite(acc, uid)
        elif not acc._throttled(uid):  # agreed, but his context did not start
            await acc._tell(uid, BROKEN)
        return
    if known is not None and known.status == "pending":
        if not acc._throttled(uid):
            await _receipt(acc, uid, ALREADY)
        return
    if command != "/start":
        if not acc._throttled(uid):
            await acc._tell(uid, ASK_START)
        return
    if known is None and await allowlist.let_in(acc, user):  # the owner named him: no card, the «пустили» at once
        acc._told[uid] = acc.monotonic()
        from planner.webapp import menu

        await menu.place(acc.main, uid)  # the door's «Планер», as after a request
        return
    if not acc._room_for_request():
        await acc._dropped(now)
        if not acc._throttled(uid):
            await acc._tell(uid, CLOSED)
        return
    acc.users[uid] = await acc.repo.request(uid, getattr(user, "full_name", "") or "",
                                            getattr(user, "username", None), now)
    acc._told[uid] = acc.monotonic()
    log.info("access request from %s", log_tag(uid))
    await _receipt(acc, uid, REQUEST_SENT)
    await acc._card(acc.users[uid])
    from planner.webapp import menu

    await menu.place(acc.main, uid)  # the door's «Планер» at once; after the card: a silent tunnel waits


async def _receipt(acc: Access, uid: int, text: str) -> None:
    """«Заявка ушла» or its repeat, with «Открыть daylik» under it when there is an address (no address: no button)."""
    from planner.webapp import menu

    markup = await menu.entry_markup(acc.main)
    msg_id = await acc._tell(uid, text, markup=markup)
    if msg_id is None and markup is not None:  # Telegram may refuse the button (non-https address): the words still go
        log.info("receipt for %s not sent with the button, sending it without", log_tag(uid))
        markup = None
        msg_id = await acc._tell(uid, text)
    await entry.request_sent(acc, uid, msg_id)
    menu.remember(acc.main, uid, msg_id, markup)


async def consent(acc: Access, uid: int, data: str | None, msg_id: int | None) -> None:
    user = acc.users.get(uid)
    if data in ("acc:fg", "acc:fgno") and user is not None and user.revoked_at is not None:
        await acc._revoked_forget(uid, data == "acc:fg", msg_id)
        return
    if user is None or user.status != "approved" or user.consent_at is not None:
        return
    if data == HERE:  # «Здесь, в чате»: the «пустили» message becomes the consent, as today's
        if msg_id is None:
            return
        try:
            await acc.main.tg.edit(msg_id, await acc._named(CONSENT), chat_id=uid, kb=consent_kb())
        except Exception:  # noqa: BLE001 - «not modified» on a second tap; it still shows the invitation then
            log.debug("let-in message not turned into the consent")
            return
        if msg_id == await acc.repo.request_line(uid):  # a stale copy that was never deleted changes no state
            await entry.invite_closed(acc, uid)
        return
    if data == MORE:  # «Подробнее»: the same message, the full text; «Согласен» stays under it
        if msg_id is not None:
            try:
                await acc.main.tg.edit(msg_id, await acc._named(CONSENT_FULL), chat_id=uid, kb=consent_kb(more=False))
            except Exception:  # noqa: BLE001 - «not modified» on a second tap; nothing else to do
                log.debug("consent message not expanded")
        return
    if data != "acc:yes":
        return
    app = msg_id is None  # from the Mini App there is no message under the tap
    acc.users[uid] = await acc.repo.consent(uid, acc.now())
    log.info("%s agreed", log_tag(uid))
    await people_stats.note_joined(acc)
    kept = await acc.repo.take_request_line(uid)  # the consent's id (entry.consent_sent)
    msg_id = msg_id or kept  # from the Mini App: the chat's consent is marked too
    if msg_id is not None:
        try:
            await acc.main.tg.edit(msg_id, await acc._named(AGREED), chat_id=uid)
        except Exception:  # noqa: BLE001 - the old message is a bonus
            log.debug("consent message not edited")
    ctx = await acc._start_or_report(uid)
    if ctx is None:
        await acc._tell(uid, BROKEN)
        return
    await ctx.kv.set(TERMS_SEEN, TERMS)  # he read today's terms: no line about what changed in them
    await acc._owner_line(f"✅ {who(acc.users[uid])} согласился и начал {'в приложении' if app else 'в чате'}")
    await acc._welcome(ctx, app=app)
    from planner.webapp import menu

    await menu.place(acc.main, uid)  # after the welcome: a silent tunnel does not hold it back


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
    group = {True: "да", False: "нет", None: "не проверить"}[await acc.in_group(user.user_id)]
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
