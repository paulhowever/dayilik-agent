"""Access: the owner in his chats, an approved person in his private chat or his own group (in his own context), nobody
else.

An approved person's update gets his context (data["ctx"], planner/tenants.py) before any handler runs; in his own
group (the registry, Tenants.host) only his own updates count, anyone else's there is dropped, the owner's too;
everything else not from OWNER_ID in the planner chat is dropped silently. Anyone else's private chat goes to the access
service (planner/services/access): /start is a request, «Согласен» starts his planner, the rest a short hint;
without the service (no OWNER_ID: setup) nothing.

A person's button under a message sent before his consent (his earlier life, before /forget or a wipe: the same
chat, a new base whose ids start at 1 again) is answered and dropped."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject

from planner import logtag
from planner.config import Settings
from planner.services import ceilings
from planner.storage import log_tag

if TYPE_CHECKING:
    from planner.tenants import Tenants

log = logging.getLogger(__name__)
DROP = object()  # _person: an update in a person's own group from someone else


def is_allowed(
    settings: Settings, *, user_id: int | None, chat_id: int | None, chat_type: str | None, text: str | None,
    group_open: bool = False, tenants: Tenants | None = None,
) -> bool:
    """The owner's update in his chats (and the groupmates' chat while its gate is open). Who the id is comes from
    the registry when there is one (Tenants.person: the owner is `main`), as in AccessMiddleware._person."""
    is_whoami = bool(text) and text.strip().split("@")[0].split(" ")[0] == "/whoami"  # type: ignore[union-attr]
    if settings.setup_mode:
        return is_whoami  # first run: only /whoami so the owner can learn the ids
    if settings.group_chat_id is not None and chat_id == settings.group_chat_id:
        # everyone in the groupmates' chat, but only while the group's gate router is mounted to answer there:
        # without it (the feature failed to start) the core handlers would serve the owner's plan to them
        return group_open
    owner = settings.owner
    known = tenants.person(user_id) is tenants.main if tenants is not None else owner.is_owner(user_id)
    if not known:
        return False
    if is_whoami:
        return True  # /whoami anywhere: the owner learns a new chat's id (the groupmates' chat)
    # No planner group (an empty PLANNER_CHAT_ID): solo mode, the owner lives in his private chat, like a guest.
    return owner.in_planner(chat_id) or chat_type == "private"


def _bot_left(event: Any) -> bool:
    """The bot itself removed from a chat (a my_chat_member update)."""
    member = getattr(event, "my_chat_member", None)
    return member is not None and member.new_chat_member.status in ("left", "kicked")


class AccessMiddleware(BaseMiddleware):
    def __init__(self, settings: Settings, *, group_open: bool = False, tenants: Tenants | None = None) -> None:
        self.settings = settings
        self.tenants = tenants
        self.group_open = group_open  # the group feature's gate router takes the groupmates' chat

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        message = getattr(event, "message", None) or getattr(event, "edited_message", None)
        text = getattr(message, "text", None) if message is not None else None
        person = self._person(user, chat)
        if person is DROP and _bot_left(event) and self.tenants is not None and chat is not None:
            person = self.tenants.get(self.tenants.host(chat.id))  # removed by anyone: its host goes home
        if person is DROP:
            log.debug("update in a person's group from someone else dropped")
            return None
        if person is not None:
            if await self._before_consent(person, event):
                return None
            data["ctx"] = person  # every handler below works on his base, his chat and his features only
            # in his own registry too: removing him (revoke, the 90-day cleanup) waits for it before his base closes
            with logtag.tagged(log_tag(person.owner.id) if person.owner.id is not None else None):
                return await person.inflight.run(self._his(person, handler, event, data))
        if is_allowed(
            self.settings,
            user_id=user.id if user else None,
            chat_id=chat.id if chat else None,
            chat_type=chat.type if chat else None,
            text=text,
            group_open=self.group_open,
            tenants=self.tenants,
        ):
            return await handler(event, data)
        if chat is not None and chat.type == "private" and user is not None and chat.id == user.id \
                and not self.settings.setup_mode:
            await self._outsider(event, message, user, data.get("ctx"))
            return None
        log.debug("update dropped by access control")
        return None

    async def _his(self, person: Any, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                   event: TelegramObject, data: dict[str, Any]) -> Any:
        if person.access is not None and person.owner.id is not None:
            try:
                await person.access.seen(person.owner.id)
            except Exception:  # bookkeeping for the 90-day cleanup: never worth his message
                log.exception("last_seen not written")
        if await self._past_ceiling(person, event):
            return None
        return await handler(event, data)

    async def _past_ceiling(self, person: Any, event: Any) -> bool:
        """His messages a day (services/ceilings; buttons are free): the first past the ceiling gets one line as an
        answer to it, the rest of the day silence."""
        message = getattr(event, "message", None) or getattr(event, "edited_message", None)
        if message is None or ceilings.exempt(message.text):
            return False
        main = self.tenants.main if self.tenants is not None else None
        verdict = await ceilings.count(person, "messages", main=main)
        if verdict == ceilings.FIRST:
            await person.tg.send(ceilings.DAY_DONE, chat_id=message.chat.id, thread_id=message.message_thread_id,
                                 reply_to=message.message_id)
        return verdict != ceilings.OK

    @staticmethod
    async def _before_consent(person: Any, event: Any) -> bool:
        """His button under a message older than his consent: answered (the spinner stops), not handled."""
        callback = getattr(event, "callback_query", None)
        shown = getattr(callback, "message", None)
        when = getattr(shown, "date", None)
        if callback is None or person.access is None or not isinstance(when, datetime) or when.timestamp() <= 0:
            return False  # an inaccessible message has no date: the handlers check their own rows
        row = person.access.users.get(person.owner.id)
        consent = datetime.fromisoformat(row.consent_at) if row is not None and row.consent_at else None
        if consent is None or when >= consent.replace(microsecond=0):  # Telegram's dates are whole seconds
            return False
        log.info("a button of %s from before his consent dropped", log_tag(person.owner.id))
        try:
            await callback.answer()
        except Exception:  # noqa: BLE001 - an expired query
            log.debug("callback answer failed")
        return True

    def _person(self, user: Any, chat: Any) -> Any:
        """An approved person writing in his own private chat or his own group: his context; DROP for anyone else
        in his group; anywhere else he is nobody."""
        if self.tenants is None or self.settings.setup_mode or user is None or chat is None:
            return None
        host = self.tenants.host(chat.id)
        if host is not None:
            ctx = self.tenants.get(host)
            return ctx if host == user.id and ctx is not None else DROP
        if chat.type != "private" or chat.id != user.id:
            return None
        ctx = self.tenants.person(user.id)
        return None if ctx is self.tenants.main else ctx  # the owner is no "person": his own branch below

    async def _outsider(self, event: Any, message: Any, user: Any, ctx: Any) -> None:
        """A private update from someone who is neither the owner nor an active person."""
        access = getattr(ctx, "access", None)
        callback = getattr(event, "callback_query", None)
        if callback is not None:
            try:
                await callback.answer()
            except Exception:  # noqa: BLE001 - an expired query
                log.debug("callback answer failed")
            if access is not None:
                held = callback.message.message_id if callback.message is not None else None
                await access.outsider_button(user.id, callback.data, held)
            return
        if message is None or getattr(event, "edited_message", None) is not None:
            return
        if access is not None:
            await access.outsider(user, message.text)


class SeenUpdates(BaseMiddleware):
    """Telegram delivers an update again when its offset was never confirmed (a restart in the deploy window, a 502
    on getUpdates): the copy is dropped before any handler. The mark goes in before the handling, so a
    crash mid-way loses that update rather than recording it twice. An edit is an update of its own: not a copy."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        ctx, update_id = data.get("ctx"), getattr(event, "update_id", None)
        if ctx is None or update_id is None:
            return await handler(event, data)
        async with ctx.db.transaction():
            await ctx.db.execute("INSERT OR IGNORE INTO seen_updates (update_id, at) VALUES (?, ?)",
                                 (update_id, ctx.clock.now().isoformat()))
            fresh = await ctx.db.fetchval("SELECT changes()")
        if not fresh:
            log.info("update %s delivered again: skipped", update_id)
            return None
        return await handler(event, data)


class InFlightMiddleware(BaseMiddleware):
    """Registers each update's handling, so a deploy waits for a message being parsed instead of cutting it."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        ctx = data.get("ctx")
        if ctx is None:
            return await handler(event, data)
        return await ctx.inflight.run(handler(event, data))
