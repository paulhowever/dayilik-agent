"""How many bytes of photos and PDFs the process holds at once: the rest wait outside, not downloaded.

A file in flight costs the bot about four times its size (base64, the request's JSON): a score of big PDFs can use up
the process's memory. One gate for everybody, bytes rather than files, so that small photos still go together;
a person has a share of it, and whoever waits is let in by turns: one person's queue takes neither the room nor the
turn."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Hashable
from contextlib import asynccontextmanager

from planner.features.media.files import MB

PART = 22 * MB  # one person's share, and the most one model call takes: the API's request is 32 MB, in base64
TOTAL = 72 * MB  # three such shares, and room for a photo (up to 5 MB) beside them
# Then the sender is told. The shutdown does not wait for it (a file let in late could not end within lifecycle.GRACE,
# 95 s): close() tells everyone who waits at once
WAIT_SECONDS = 90.0


class Busy(Exception):
    """The file's turn did not come in WAIT_SECONDS, or the process is stopping."""


class Gate:
    def __init__(self) -> None:
        self._held: dict[Hashable, int] = {}
        # person -> his files in their order; the person let in last is the last one here
        self._waiting: dict[Hashable, deque[tuple[int, asyncio.Future[bool]]]] = {}
        self._closed = False

    def close(self) -> None:
        """The process is stopping: whoever waits, or comes now, gets Busy; whoever is inside goes on to the end."""
        self._closed = True
        for queue in self._waiting.values():
            for _, turn in queue:
                if not turn.done():
                    turn.set_result(False)

    @asynccontextmanager
    async def place(self, person: Hashable, size: int) -> AsyncIterator[None]:
        """Room for `size` bytes (at most PART) of this person's, held till the block ends; Busy if it took too long."""
        if self._closed:
            raise Busy
        turn: asyncio.Future[bool] = asyncio.get_running_loop().create_future()  # True: let in, False: closed
        entry = (size, turn)
        self._waiting.setdefault(person, deque()).append(entry)
        self._let_in()
        try:
            try:
                async with asyncio.timeout(WAIT_SECONDS):
                    let_in = await turn
            except TimeoutError as exc:
                raise Busy from exc
            if not let_in:
                raise Busy
            yield
        finally:  # the end, a timeout or a cancellation, also one that came as he was being let in
            if turn.done() and not turn.cancelled() and turn.result():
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
            return False  # done: cancelled while waiting (or closed), his task takes it away as it runs
        turn.set_result(True)
        self._held[person] = mine + size
        queue.popleft()
        del self._waiting[person]
        if queue:
            self._waiting[person] = queue  # to the end of the round
        return True
