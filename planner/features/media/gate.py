
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Hashable
from contextlib import asynccontextmanager

from planner.features.media.files import MB

PART = 22 * MB  # one person's share, and the most one model call takes: the API's request is 32 MB, in base64
TOTAL = 72 * MB  # three such shares, and room for a photo (up to 5 MB) beside them
WAIT_SECONDS = 90.0


class Busy(Exception):
    pass


class Gate:
    def __init__(self) -> None:
        self._held: dict[Hashable, int] = {}
        # person -> his files in their order; the person let in last is the last one here
        self._waiting: dict[Hashable, deque[tuple[int, asyncio.Future[None]]]] = {}

    @asynccontextmanager
    async def place(self, person: Hashable, size: int) -> AsyncIterator[None]:
        """Room for `size` bytes (at most PART) of this person's, held till the block ends; Busy if it took too long."""
        turn = asyncio.get_running_loop().create_future()
        entry = (size, turn)
        self._waiting.setdefault(person, deque()).append(entry)
        self._let_in()
        try:
            try:
                async with asyncio.timeout(WAIT_SECONDS):
                    await turn
            except TimeoutError as exc:
                raise Busy from exc
            yield
        finally:  # the end, a timeout or a cancellation, also one that came as he was being let in
            if turn.done() and not turn.cancelled():
                self._held[person] -= size
                if not self._held[person]:
                    del self._held[person]
            else:
                self._waiting[person].remove(entry)
                if not self._waiting[person]:
                    del self._waiting[person]
            self._let_in()

    def _let_in(self) -> None:
        """Everyone who fits now, a file of each in turn."""
        while any([self._next_of(person) for person in list(self._waiting)]):
            pass

    def _next_of(self, person: Hashable) -> bool:
        queue = self._waiting[person]
        size, turn = queue[0]
        mine = self._held.get(person, 0)
        if turn.done() or mine + size > PART or sum(self._held.values()) + size > TOTAL:
            return False
        turn.set_result(None)
        self._held[person] = mine + size
        queue.popleft()
        del self._waiting[person]
        if queue:
            self._waiting[person] = queue  # to the end of the round
        return True
