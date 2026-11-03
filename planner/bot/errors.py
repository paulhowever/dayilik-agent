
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


def build_error_handler(ctx: AppContext) -> Callable[[ErrorEvent], Awaitable[bool]]:
    last: dict[str, datetime] = {}  # exception type -> when the owner was last told

    async def on_error(event: ErrorEvent, **data: Any) -> bool:
        exc = event.exception
        name = type(exc).__name__
        await (data.get("ctx") or ctx).metrics.note("error", name)  # the person's own base
        log.error("update %s failed: %s", event.update.update_id, name, exc_info=exc)
        query = event.update.callback_query
        if query is not None:
            try:
                await query.answer()
            except Exception:  # noqa: BLE001 - the button may be too old to answer
                log.debug("could not answer the failed button")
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
