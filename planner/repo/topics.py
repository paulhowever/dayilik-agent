"""Forum topics and their roles (summary, itmo, бот, …)."""

from __future__ import annotations

from dataclasses import dataclass

from planner.db import Database
from planner.topics import (
    ALWAYS_QUIET, IGNORED_ROLES, KNOWN_ROLES, UNREAD_ROLES, thread_from_key, thread_key, topic_role,
)


@dataclass
class Topic:
    thread_id: int | None
    name: str
    role: str


def chat_role(bot_topic: str | None) -> str:
    """The role of the «бот» chat topic from the setting bot_topic. A value saved before the rule refused it
    (docs, a plan topic) falls back to bot."""
    role = bot_topic or "bot"
    refused = role in ALWAYS_QUIET or role in IGNORED_ROLES or role in UNREAD_ROLES or role == "general"
    return "bot" if refused else role  # gym, it…, General: the bot does not read the answers there


class TopicsRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def upsert(self, thread_id: int | None, name: str, role: str | None = None) -> Topic:
        role = role or topic_role(name)
        await self.db.execute(
            "INSERT INTO topics (thread_id, name, role) VALUES (?, ?, ?)"
            " ON CONFLICT (thread_id) DO UPDATE SET name = excluded.name, role = excluded.role",
            (thread_key(thread_id), name, role),
        )
        return Topic(thread_id, name, role)

    async def rename(self, thread_id: int | None, name: str) -> None:
        """A topic renamed in Telegram keeps its role unless the new name itself means a known role
        («бот» → «asks» is still the bot's chat; «заметки» → «итмо» becomes itmo)."""
        new_role = topic_role(name)
        current = await self.role_for(thread_id)
        if current is not None and new_role not in KNOWN_ROLES:
            await self.db.execute("UPDATE topics SET name = ? WHERE thread_id = ?", (name, thread_key(thread_id)))
            return
        await self.upsert(thread_id, name, new_role)

    async def learn(self, thread_id: int | None, name: str) -> None:
        """Remember a topic seen in forum service data without overriding a manual /topic binding."""
        await self.db.execute(
            "INSERT OR IGNORE INTO topics (thread_id, name, role) VALUES (?, ?, ?)",
            (thread_key(thread_id), name, topic_role(name)),
        )

    async def role_for(self, thread_id: int | None) -> str | None:
        row = await self.db.fetchone("SELECT role FROM topics WHERE thread_id = ?", (thread_key(thread_id),))
        if row:
            return row[0]
        return "general" if thread_id is None else None

    async def thread_for(self, role: str) -> int | None:
        """Thread id for a role; General and unknown roles map to None (the General topic)."""
        row = await self.db.fetchone("SELECT thread_id FROM topics WHERE role = ? ORDER BY thread_id LIMIT 1", (role,))
        return thread_from_key(row[0]) if row else None

    async def bot_thread(self, bot_topic: str | None = "bot") -> int | None:
        """The «бот» chat topic (bot_topic is the setting of that name, see chat_role)."""
        return await self.thread_for(chat_role(bot_topic))

    async def feed_thread(self, bot_topic: str | None = "bot") -> int | None:
        """Where the bot's summaries go: the feed («лента», role feed) once it is bound, else its chat topic
        (bot_topic, the setting). The dialog itself always stays in the chat topic."""
        if await self.known("feed"):
            return await self.thread_for("feed")
        return await self.bot_thread(bot_topic)

    async def forget(self, thread_ids: list[int]) -> None:
        """Drop these topics' rows (a person's group unbound: his private chat has no topics)."""
        for thread_id in thread_ids:
            await self.db.execute("DELETE FROM topics WHERE thread_id = ?", (thread_key(thread_id),))

    async def known(self, role: str) -> bool:
        return await self.db.fetchone("SELECT 1 FROM topics WHERE role = ?", (role,)) is not None

    async def all(self) -> list[Topic]:
        rows = await self.db.fetchall("SELECT thread_id, name, role FROM topics ORDER BY thread_id")
        return [Topic(thread_from_key(r[0]), r[1], r[2]) for r in rows]
