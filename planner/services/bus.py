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


@dataclass
class LinesClosed:
    """Plan lines an edit of the owner's message just closed: (item, struck through) each (the praise listens)."""

    topic: str | None
    closed: list[tuple[Item, bool]]


@dataclass
class EveningDone:
    """«Сделано» pressed on a line of the evening message (the praise listens)."""

    item: Item


Event = ItemEvent | LinesClosed | EveningDone
Handler = Callable[[Event], Awaitable[None]]


class EventBus:
    def __init__(self) -> None:
        self._handlers: list[Handler] = []

    def subscribe(self, handler: Handler) -> None:
        self._handlers.append(handler)

    async def publish(self, event: Event) -> None:
        for handler in self._handlers:
            try:
                await handler(event)
            except Exception:
                if isinstance(event, ItemEvent):
                    log.exception("item event handler failed (%s, item %s)", event.kind, event.item.id)
                else:
                    log.exception("%s handler failed", type(event).__name__)
