"""A handler that fails is not silent: the error goes to the log, and the owner gets one short line in «бот».

Jobs already report their failures (scheduler); this does the same for update handlers. The line names only the
exception type (no message text), at most once an hour per type, through the notifier (quiet hours, mutes), into
the owner's «бот» topic: never into the groupmates' chat, whatever chat the update came from. A pressed button
gets its answer, so its spinner stops.

When the update was another person's (a guest's own context), he gets one line too, through his own messenger into
his own private chat: no type, no text, at most once an hour per (person, type). The owner's failure has no
second line, and nothing goes to a removed person or into the groupmates' chat.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from planner import logtag
from planner.services.metrics import word
from planner.storage import log_tag

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from aiogram.types import ErrorEvent

    from planner.context import AppContext

log = logging.getLogger(__name__)

EVERY = timedelta(hours=1)  # one line per exception type an hour: a broken handler on every message is one line


def error_text(name: str) -> str:
    return f"⚠️ Не получилось обработать сообщение ({name}), подробности в логах"


GUEST_ERROR = "Что-то сломалось — попробуй ещё раз, владелец уже знает."  # another person's line: no type, no text


def error_key(name: str, update: Any) -> str:
    """`<type>_<what was pressed>` for usage_events: the update's kind (message, command, a button's `callback_data`
    up to the first colon), never a text. At most 32 characters; the type gives way to the kind."""
    try:
        kind = update.event_type
    except Exception:  # noqa: BLE001 - an update of no known kind
        kind = "update"
    if kind == "callback_query":
        kind = (update.callback_query.data or "button").split(":")[0]
    elif kind == "message":
        text = getattr(update.message, "text", None) or ""
        kind = "command" if text.startswith("/") else "message"
    kind = word(kind)[:16]
    return f"{word(name)[:31 - len(kind)]}_{kind}"


def _removed(main: AppContext, person: AppContext) -> bool:
    """A person's context no longer in the registry (planner/tenants.py): removed while his update ran."""
    if person is main or person.runs_instance or main.tenants is None:
        return False
    return main.tenants.get(person.owner.id) is not person


async def _answer(query: Any) -> None:
    if query is None:
        return
    try:
        await query.answer()
    except Exception:  # noqa: BLE001 - the button may be too old to answer
        log.debug("could not answer the failed button")


def build_error_handler(ctx: AppContext) -> Callable[[ErrorEvent], Awaitable[bool]]:
    last: dict[str, datetime] = {}  # exception type -> when the owner was last told
    told: dict[tuple[int, str], datetime] = {}  # (person id, exception type) -> when he was last told

    async def tell_owner(name: str, now: datetime) -> None:
        if name in last and now - last[name] < EVERY:
            return
        last[name] = now
        try:
            await ctx.notifier.send("error", error_text(name), topic="bot")
        except Exception:  # the report must never fail the update loop
            log.exception("could not report the failed update")

    async def tell_person(person: AppContext, name: str, now: datetime) -> None:
        """His own line into his own private chat, never where the update came from (the groupmates' chat is the
        owner's context, not his): no type and no text of his, one an hour per (person, type)."""
        uid, chat = person.owner.id, person.owner.dm_chat
        if person.runs_instance or uid is None or chat is None or chat == person.group_chat:
            return
        if (uid, name) in told and now - told[uid, name] < EVERY:
            return
        told[uid, name] = now
        try:
            await person.tg.send(GUEST_ERROR, chat_id=chat)
        except Exception:  # he may have blocked the bot: the report must never fail the update loop
            log.exception("could not tell the person about the failed update")

    async def on_error(event: ErrorEvent, **data: Any) -> bool:
        exc = event.exception
        name = type(exc).__name__
        person = data.get("ctx") or ctx
        query = event.update.callback_query
        if _removed(ctx, person):  # revoked or forgotten mid-update: his base is closed, nothing to tell the owner
            log.info("update %s of a removed person failed: %s", event.update.update_id, name)
            await _answer(query)
            return True
        await person.metrics.note("error", error_key(name, event.update))  # the person's own base
        # his tag on the line even when this handler runs outside his update's middleware
        with logtag.tagged(None if person is ctx or person.owner.id is None else log_tag(person.owner.id)):
            log.error("update %s failed: %s", event.update.update_id, name, exc_info=exc)
        await _answer(query)
        now = ctx.clock.now()
        await tell_owner(name, now)
        await tell_person(person, name, now)
        return True

    return on_error
