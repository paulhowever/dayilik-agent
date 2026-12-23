"""Who may use the planner besides the owner (data/common.db).

The owner is never a row: he is OWNER_ID. A row is pending (asked with /start), approved (let in; he uses the bot
once consent_at is set) or blocked (blocked_until: he may ask again after it; NULL: never). revoked_at: the owner
closed his access, his folder goes 30 days later. last_seen and warned_at: the 90-day inactivity cleanup.

chats: a person's own group, one group per person and one person per group; the middleware
finds his context by it (planner/tenants.py keeps the map), his row there overrides PLANNER_CHAT_ID for the owner.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from planner.db import Database

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id        INTEGER PRIMARY KEY,
    name           TEXT NOT NULL DEFAULT '',
    username       TEXT,
    status         TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'blocked')),
    blocked_until  TEXT,
    requested_at   TEXT NOT NULL,
    request_msg_id INTEGER,
    decided_by     INTEGER,
    decided_at     TEXT,
    consent_at     TEXT,
    revoked_at     TEXT,
    last_seen      TEXT,
    warned_at      TEXT
);
-- the «заявка ушла» in the private chat, deleted once the owner decides (services/access/entry.py)
CREATE TABLE IF NOT EXISTS request_lines (
    user_id INTEGER PRIMARY KEY,
    msg_id  INTEGER NOT NULL
);
-- the owner's whitelist (/allow, services/access/allowlist.py): `who` is a lowercase nick without @ or a numeric id
-- (a nick never starts with a digit); used_by: the uid whose /start used it, once — a later holder of the nick asks
CREATE TABLE IF NOT EXISTS allowed (
    who      TEXT PRIMARY KEY,
    added_at TEXT NOT NULL,
    used_by  INTEGER,
    used_at  TEXT
);
"""


CHATS_SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    chat_id  INTEGER PRIMARY KEY,
    user_id  INTEGER NOT NULL UNIQUE,
    bound_at TEXT NOT NULL
);
"""


@dataclass
class User:
    user_id: int
    name: str
    username: str | None
    status: str
    blocked_until: str | None
    requested_at: str
    request_msg_id: int | None
    decided_by: int | None
    decided_at: str | None
    consent_at: str | None
    revoked_at: str | None
    last_seen: str | None
    warned_at: str | None

    @property
    def active(self) -> bool:
        """He uses the bot: let in and agreed."""
        return self.status == "approved" and self.consent_at is not None

    @property
    def left_himself(self) -> bool:
        """Out by his own /forget whose wipe failed: his folder is being deleted, not kept for a «Разблокировать»."""
        return self.revoked_at is not None and self.decided_by == self.user_id

    def blocked_at(self, now: datetime) -> bool:
        """Blocked and not allowed to ask again yet."""
        if self.status != "blocked":
            return False
        return self.blocked_until is None or datetime.fromisoformat(self.blocked_until) > now


class UsersRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def setup(self) -> None:
        await self.db.apply_schema(SCHEMA)

    async def get(self, user_id: int) -> User | None:
        row = await self.db.fetchone("SELECT * FROM users WHERE user_id = ?", (user_id,))
        return User(**dict(row)) if row is not None else None

    async def all(self) -> list[User]:
        return [User(**dict(r)) for r in await self.db.fetchall("SELECT * FROM users ORDER BY requested_at")]

    async def request(self, user_id: int, name: str, username: str | None, at: datetime) -> User:
        """A new request (or a new one after a rejection ran out): pending, any earlier decision forgotten."""
        await self.db.execute(
            "INSERT INTO users (user_id, name, username, status, requested_at) VALUES (?, ?, ?, 'pending', ?) "
            "ON CONFLICT(user_id) DO UPDATE SET name = excluded.name, username = excluded.username, "
            "status = 'pending', blocked_until = NULL, requested_at = excluded.requested_at, request_msg_id = NULL, "
            "decided_by = NULL, decided_at = NULL, consent_at = NULL, revoked_at = NULL, last_seen = NULL, "
            "warned_at = NULL",
            (user_id, name, username, at.isoformat()))
        return await self._must(user_id)

    async def set_card(self, user_id: int, msg_id: int) -> None:
        await self.db.execute("UPDATE users SET request_msg_id = ? WHERE user_id = ?", (msg_id, user_id))

    async def decide(self, user_id: int, status: str, by: int | None, at: datetime, *,
                     until: datetime | None = None) -> User:
        await self.db.execute(
            "UPDATE users SET status = ?, blocked_until = ?, decided_by = ?, decided_at = ? WHERE user_id = ?",
            (status, until.isoformat() if until else None, by, at.isoformat(), user_id))
        return await self._must(user_id)

    async def consent(self, user_id: int, at: datetime) -> User:
        await self.db.execute("UPDATE users SET consent_at = ?, last_seen = ? WHERE user_id = ?",
                              (at.isoformat(), at.isoformat(), user_id))
        return await self._must(user_id)

    async def revoke(self, user_id: int, by: int | None, at: datetime) -> User:
        """Blocked for good; his folder stays 30 days (revoked_at), «Разблокировать» brings him back."""
        await self.db.execute(
            "UPDATE users SET status = 'blocked', blocked_until = NULL, decided_by = ?, decided_at = ?, "
            "revoked_at = ? WHERE user_id = ?", (by, at.isoformat(), at.isoformat(), user_id))
        return await self._must(user_id)

    async def restore(self, user_id: int) -> User:
        """Back as he was before the revocation: approved, his consent kept."""
        await self.db.execute(
            "UPDATE users SET status = 'approved', blocked_until = NULL, revoked_at = NULL, warned_at = NULL "
            "WHERE user_id = ?", (user_id,))
        return await self._must(user_id)

    async def purged(self, user_id: int) -> User:
        """His folder is gone: nothing left to restore."""
        await self.db.execute("UPDATE users SET revoked_at = NULL, consent_at = NULL WHERE user_id = ?", (user_id,))
        return await self._must(user_id)

    async def seen(self, user_id: int, at: datetime) -> None:
        await self.db.execute("UPDATE users SET last_seen = ?, warned_at = NULL WHERE user_id = ?",
                              (at.isoformat(), user_id))

    async def warned(self, user_id: int, at: datetime) -> None:
        await self.db.execute("UPDATE users SET warned_at = ? WHERE user_id = ?", (at.isoformat(), user_id))

    async def delete(self, user_id: int) -> None:
        await self.db.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
        await self.db.execute("DELETE FROM request_lines WHERE user_id = ?", (user_id,))

    async def request_line(self, user_id: int) -> int | None:
        row = await self.db.fetchone("SELECT msg_id FROM request_lines WHERE user_id = ?", (user_id,))
        return int(row["msg_id"]) if row is not None else None

    async def set_request_line(self, user_id: int, msg_id: int) -> None:
        await self.db.execute("INSERT INTO request_lines (user_id, msg_id) VALUES (?, ?) "
                              "ON CONFLICT(user_id) DO UPDATE SET msg_id = excluded.msg_id", (user_id, msg_id))

    async def take_request_line(self, user_id: int) -> int | None:
        found = await self.request_line(user_id)
        if found is not None:
            await self.db.execute("DELETE FROM request_lines WHERE user_id = ?", (user_id,))
        return found

    async def allowed(self) -> list[Allowed]:
        return [Allowed(**dict(r)) for r in await self.db.fetchall("SELECT * FROM allowed ORDER BY added_at, who")]

    async def allow(self, who: str, at: datetime) -> None:
        """A new entry, or a used one armed again (the owner's explicit choice)."""
        await self.db.execute("INSERT INTO allowed (who, added_at) VALUES (?, ?) ON CONFLICT(who) DO UPDATE SET "
                              "added_at = excluded.added_at, used_by = NULL, used_at = NULL", (who, at.isoformat()))

    async def disallow(self, who: str) -> bool:
        """Removes an unused entry; a used one stays as the record of who came."""
        found = await self.db.fetchone("SELECT used_by FROM allowed WHERE who = ?", (who,))
        if found is None or found["used_by"] is not None:
            return False
        await self.db.execute("DELETE FROM allowed WHERE who = ? AND used_by IS NULL", (who,))
        return True

    async def use_allowed(self, who: str, user_id: int, at: datetime) -> None:
        await self.db.execute("UPDATE allowed SET used_by = ?, used_at = ? WHERE who = ? AND used_by IS NULL",
                              (user_id, at.isoformat(), who))

    async def _must(self, user_id: int) -> User:
        user = await self.get(user_id)
        if user is None:
            raise LookupError(f"no users row for {user_id}")
        return user


@dataclass(frozen=True)
class Allowed:
    who: str
    added_at: str
    used_by: int | None
    used_at: str | None


@dataclass(frozen=True)
class BoundChat:
    chat_id: int
    user_id: int
    bound_at: str


class ChatsRepo:
    """The registry «chat → person» (data/common.db): whose group a group is."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def setup(self) -> None:
        await self.db.apply_schema(CHATS_SCHEMA)

    async def all(self) -> list[BoundChat]:
        return [BoundChat(**dict(r)) for r in await self.db.fetchall("SELECT * FROM chats ORDER BY bound_at")]

    async def chat_of(self, user_id: int) -> int | None:
        return await self.db.fetchval("SELECT chat_id FROM chats WHERE user_id = ?", (user_id,))

    async def bind(self, user_id: int, chat_id: int, at: datetime) -> None:
        """His group (his earlier one let go in the same transaction); another person's group is an IntegrityError
        and leaves his row as it was."""
        async with self.db.transaction():
            await self.db.execute("DELETE FROM chats WHERE user_id = ?", (user_id,))
            await self.db.execute("INSERT INTO chats (chat_id, user_id, bound_at) VALUES (?, ?, ?)",
                                  (chat_id, user_id, at.isoformat()))

    async def unbind(self, user_id: int) -> None:
        await self.db.execute("DELETE FROM chats WHERE user_id = ?", (user_id,))
