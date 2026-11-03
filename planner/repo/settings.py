"""The settings table: runtime settings (planner/settings.py registry) and the bot's own «state:» keys."""

from __future__ import annotations

import json
import logging
from typing import Any

from planner.db import Database
from planner.settings import REGISTRY, default_of, is_known

log = logging.getLogger(__name__)


class KVSettings:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.seen: dict[str, Any] = {}  # the last value read or written, for sync code (the parser)

    async def get(self, key: str) -> Any:
        row = await self.db.fetchone("SELECT value FROM settings WHERE key = ?", (key,))
        if row is None and not is_known(key):
            # a warning, not an error: one missed registration must not take a job down
            log.warning("setting %s is not registered", key)
        value = default_of(key) if row is None else json.loads(row[0])
        self.seen[key] = value
        return value

    async def has(self, key: str) -> bool:
        """A row is stored for the key: «never set» (the default) is not «set to the default»."""
        return await self.db.fetchone("SELECT 1 FROM settings WHERE key = ?", (key,)) is not None

    async def set(self, key: str, value: Any) -> None:
        await self.db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self.seen[key] = value

    async def fill(self, values: dict[str, Any]) -> None:
        """Write each value only where its key has no row yet: what was set before stays."""
        await self.db.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING",
            [(key, json.dumps(value, ensure_ascii=False)) for key, value in values.items()],
        )
        for key in values:
            self.seen.pop(key, None)

    async def all(self) -> dict[str, Any]:
        data = {key: default_of(key) for key in REGISTRY}
        for row in await self.db.fetchall("SELECT key, value FROM settings"):
            data[row[0]] = json.loads(row[1])
        self.seen.update(data)
        return data
