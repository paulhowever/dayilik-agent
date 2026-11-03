
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from aiogram.types import ErrorEvent

    from planner.context import AppContext

log = logging.getLogger(__name__)

EVERY = timedelta(hours=1)  # one line per exception type an hour: a broken handler on every message is one line


def error_text(name: str) -> str:
    return f"⚠️ Не получилось обработать сообщение ({name}), подробности в логах"


def _removed(main: AppContext, person: AppContext) -> bool:
    """A person's context no longer in the registry (planner/tenants.py): removed while his update ran."""
    if person is main or person.is_main or main.tenants is None:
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

    async def on_error(event: ErrorEvent, **data: Any) -> bool:
        exc = event.exception
        name = type(exc).__name__
        person = data.get("ctx") or ctx
        query = event.update.callback_query
        if _removed(ctx, person):  # revoked or forgotten mid-update: his base is closed, nothing to tell the owner
            log.info("update %s of a removed person failed: %s", event.update.update_id, name)
            await _answer(query)
            return True
        await person.metrics.note("error", name)  # the person's own base
        log.error("update %s failed: %s", event.update.update_id, name, exc_info=exc)
        await _answer(query)
        now = ctx.clock.now()
        if name in last and now - last[name] < EVERY:
            return True
        last[name] = now
        try:
            await ctx.notifier.send("error", error_text(name), topic="bot")
        except Exception:  # the report must never fail the update loop
            log.exception("could not report the failed update")
        return True

    return on_error
