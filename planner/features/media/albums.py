"""Albums arrive as separate messages sharing a media_group_id: collect them for a moment, then handle as one."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger(__name__)

ALBUM_WAIT = 1.5  # seconds after the first part: Telegram delivers the rest of an album within a second


class AlbumBuffer:
    """add() keeps the parts under one key; wait seconds after the first one, flush gets all of them in order."""

    def __init__(self, wait: float = ALBUM_WAIT) -> None:
        self.wait = wait
        self._parts: dict[Any, list[Any]] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def add(self, key: Any, part: Any, flush: Callable[[list[Any]], Awaitable[None]]) -> None:
        first = key not in self._parts
        self._parts.setdefault(key, []).append(part)
        if first:
            task = asyncio.create_task(self._flush(key, flush))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _flush(self, key: Any, flush: Callable[[list[Any]], Awaitable[None]]) -> None:
        await asyncio.sleep(self.wait)
        parts = self._parts.pop(key, [])
        try:
            await flush(parts)
        except Exception:
            log.exception("album handling failed")

    async def drain(self) -> None:
        """Wait for the pending albums (tests, shutdown)."""
        while self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    def cancel(self) -> None:
        for task in self._tasks:
            task.cancel()
        self._parts.clear()
