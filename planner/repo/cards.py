"""Cards: bot messages with buttons, one per item."""

from __future__ import annotations

from dataclasses import dataclass

from planner.clock import Clock
from planner.db import Database


@dataclass
class Card:
    id: int
    chat_id: int
    bot_msg_id: int
    item_id: int
    state: str
    category: str


def _card(row: object) -> Card:
    r = dict(row)  # type: ignore[call-overload]
    return Card(
        id=r["id"], chat_id=r["chat_id"], bot_msg_id=r["bot_msg_id"], item_id=r["item_id"],
        state=r["state"], category=r["category"],
    )


class CardsRepo:
    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock

    async def insert(
        self, chat_id: int, bot_msg_id: int, item_id: int, category: str, *, state: str = "shown"
    ) -> Card:
        now = self.clock.now().isoformat()
        card_id = await self.db.execute(
            "INSERT INTO cards (chat_id, bot_msg_id, item_id, state, category, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (chat_id, bot_msg_id, item_id, state, category, now, now),
        )
        return Card(card_id, chat_id, bot_msg_id, item_id, state, category)

    async def by_message(self, chat_id: int, bot_msg_id: int) -> Card | None:
        row = await self.db.fetchone(
            "SELECT * FROM cards WHERE chat_id = ? AND bot_msg_id = ?", (chat_id, bot_msg_id)
        )
        return _card(row) if row else None

    async def for_item(self, item_id: int) -> list[Card]:
        rows = await self.db.fetchall("SELECT * FROM cards WHERE item_id = ? ORDER BY id", (item_id,))
        return [_card(r) for r in rows]

    async def set_state(self, card_id: int, state: str) -> None:
        await self.db.execute(
            "UPDATE cards SET state = ?, updated_at = ? WHERE id = ?",
            (state, self.clock.now().isoformat(), card_id),
        )
