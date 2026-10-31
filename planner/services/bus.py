"""In-process event bus: features react to item changes (e.g. refresh the pinned week)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from planner.models import Item

log = logging.getLogger(__name__)


@dataclass
class ItemEvent:
    # create | accept | reject | update | done | stage | drop | reopen | postpone | edit | undo
    kind: str
    item: Item
    before: Item | None = None
    group_id: str | None = None  # the journal group of the change: a consequence joins it to be undone with it


Handler = Callable[[ItemEvent], Awaitable[None]]


class EventBus:
    def __init__(self) -> None:
        self._handlers: list[Handler] = []

    def subscribe(self, handler: Handler) -> None:
        self._handlers.append(handler)

    async def publish(self, event: ItemEvent) -> None:
        for handler in self._handlers:
            try:
                await handler(event)
            except Exception:
                log.exception("item event handler failed (%s, item %s)", event.kind, event.item.id)
