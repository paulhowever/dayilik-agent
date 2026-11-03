"""Is the bot really talking to Telegram? The heartbeat file follows this, not the scheduler.

A request middleware on the bot's session notes the time of every getUpdates that succeeded (the 50 s long poll
makes one a minute): a send that works while polling is dead must not keep the heartbeat fresh. The heartbeat job
writes data/heartbeat only while that time is fresh, so a revoked token, a dead route to api.telegram.org or a
polling loop that died all make it go stale and deploy/watchdog.sh tells the owner. A 409 Conflict on getUpdates
(a second instance polling with the same token) leaves data/conflict, which the watchdog reports as such; the first
successful getUpdates afterwards removes it.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType
from aiogram.exceptions import TelegramConflictError

if TYPE_CHECKING:
    from aiogram import Bot
    from aiogram.methods.base import TelegramMethod

log = logging.getLogger(__name__)

FRESH_SECONDS = 180  # three long polls: a healthy loop answers at least every ~50 s
CONFLICT_FILE = "conflict"


class TelegramLiveness(BaseRequestMiddleware):
    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)
        self.last_ok: float | None = None  # time.monotonic() of the last successful getUpdates
        self.in_conflict = False

    def fresh(self, now: float | None = None) -> bool:
        if self.last_ok is None:
            return False
        return (time.monotonic() if now is None else now) - self.last_ok <= FRESH_SECONDS

    def _conflict(self) -> None:
        if not self.in_conflict:
            log.error("Telegram 409 Conflict: another instance polls with this token")
            self.in_conflict = True
        try:  # rewritten on every 409, so its mtime says the conflict is still going on
            (self.data_dir / CONFLICT_FILE).write_text(time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="utf-8")
        except OSError as exc:
            log.warning("conflict marker not written: %s", type(exc).__name__)

    def _resolved(self) -> None:
        self.in_conflict = False
        try:
            (self.data_dir / CONFLICT_FILE).unlink(missing_ok=True)
        except OSError as exc:
            log.warning("conflict marker not removed: %s", type(exc).__name__)
        log.info("Telegram polling works again after a 409 Conflict")

    async def __call__(self, make_request: NextRequestMiddlewareType, bot: Bot, method: TelegramMethod[Any]) -> Any:
        polling = type(method).__name__ == "GetUpdates"
        try:
            result = await make_request(bot, method)
        except TelegramConflictError:
            if polling:
                self._conflict()
            raise
        if not polling:
            return result
        self.last_ok = time.monotonic()
        if (self.in_conflict or (self.data_dir / CONFLICT_FILE).exists()):
            self._resolved()
        return result


TELEGRAM: TelegramLiveness | None = None  # set by app.py; None (tests, scripts) means "don't gate the heartbeat"


def install(bot: Bot, data_dir: str | Path) -> TelegramLiveness:
    global TELEGRAM
    TELEGRAM = TelegramLiveness(data_dir)
    bot.session.middleware(TELEGRAM)
    return TELEGRAM
