"""Whose line it is: a person's `log_tag` in every log line written while his update or job runs.

The tag lives in a ContextVar (each asyncio task has its own copy, so two updates at once never mix); a
`logging.Filter` puts it into the record as `%(person)s`: ` [u1a2b3c4d]` for a guest, empty for the owner and for
lines outside an update, so those keep their old format. Only the hashed tag, never an id, a name or a text.
"""

from __future__ import annotations

import logging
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
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, PersonFilter) for f in handler.filters):
            handler.addFilter(PersonFilter())
