"""Whose line it is: a person's `log_tag` in every log line written while his update or job runs.

The tag lives in a ContextVar (each asyncio task has its own copy, so two updates at once never mix); a
`logging.Filter` puts it into the record as `%(person)s`: ` [u1a2b3c4d]` for a guest, empty for the owner and for
lines outside an update, so those keep their old format. Only the hashed tag, never an id, a name or a text.
"""

from __future__ import annotations

import logging
import time
import traceback
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

_tag: ContextVar[str] = ContextVar("person_tag", default="")

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s%(person)s: %(message)s"


def current() -> str:
    return _tag.get()


@contextmanager
def tagged(tag: str | None) -> Iterator[None]:
    """The tag for what runs inside (an empty one: no tag, the owner's lines); the previous one comes back after."""
    token = _tag.set(tag or "")
    try:
        yield
    finally:
        _tag.reset(token)


class PersonFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        tag = _tag.get()
        record.person = f" [{tag}]" if tag else ""
        return True


def install() -> None:
    """The filter on every handler of the root logger (a filter on a logger skips records from its children), and
    the ring buffer of tagged lines (below) as one more handler."""
    root = logging.getLogger()
    for handler in root.handlers:
        if not any(isinstance(f, PersonFilter) for f in handler.filters):
            handler.addFilter(PersonFilter())
    if BUFFER not in root.handlers:
        root.addHandler(BUFFER)


# --- the ring buffer: a person's last log lines, for his ticket ---

KEEP = 200  # lines per tag
WINDOW = 30 * 60  # seconds: older lines are not given out
TRACE = 4096  # characters of a traceback kept (its tail: the frame that failed)


class TagBuffer(logging.Handler):
    """The last KEEP lines of each tagged update or job, in memory (a restart empties it: that is fine). Lines without
    a tag (the owner's, those outside an update) are not kept: a ticket takes only its author's own lines."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: dict[str, deque[tuple[float, str]]] = {}

    def emit(self, record: logging.LogRecord) -> None:
        tag = _tag.get()
        if not tag:
            return
        try:
            stamp = time.strftime("%H:%M:%S", time.gmtime(record.created))
            line = f"{stamp} {record.levelname} {record.name}: {record.getMessage()}"
            if record.exc_info:
                trace = "".join(traceback.format_exception(*record.exc_info))
                line += "\n" + trace[-TRACE:]
        except Exception:  # noqa: BLE001 - a log line must never fail its caller
            return
        self.lines.setdefault(tag, deque(maxlen=KEEP)).append((record.created, line))

    def tail(self, tag: str, now: float | None = None) -> list[str]:
        """His lines of the last WINDOW seconds, oldest first (UTC times)."""
        since = (time.time() if now is None else now) - WINDOW
        return [line for at, line in self.lines.get(tag, ()) if at >= since]


BUFFER = TagBuffer()
