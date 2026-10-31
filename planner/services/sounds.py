
from __future__ import annotations

import random
from typing import TYPE_CHECKING

from aiogram.types import Message

if TYPE_CHECKING:
    from planner.context import AppContext

SOUND_BOTS = ("sounds",)  # @sounds; clips via other inline audio bots can be added here


def clip_of(message: Message) -> tuple[str, str, str, str] | None:
    """(file_unique_id, file_id, kind, title) of an audio file or of a voice sent via a sounds bot."""
    if message.audio is not None:
        a = message.audio
        title = " — ".join(p for p in (a.performer, a.title) if p) or a.file_name or "звук"
        return a.file_unique_id, a.file_id, "audio", title
    via = (message.via_bot.username or "").lower() if message.via_bot else ""
    if message.voice is not None and via in SOUND_BOTS:
        return message.voice.file_unique_id, message.voice.file_id, "voice", message.caption or "звук"
    return None


async def add(ctx: AppContext, unique_id: str, file_id: str, kind: str, title: str) -> bool:
    if await ctx.db.fetchone("SELECT 1 FROM praise_sounds WHERE file_unique_id = ?", (unique_id,)):
        return False
    await ctx.db.execute(
        "INSERT INTO praise_sounds (file_unique_id, file_id, kind, title, added_at) VALUES (?, ?, ?, ?, ?)",
        (unique_id, file_id, kind, title[:200], ctx.clock.now().isoformat()),
    )
    return True


async def count(ctx: AppContext) -> int:
    return int(await ctx.db.fetchval("SELECT COUNT(*) FROM praise_sounds") or 0)


async def titles(ctx: AppContext) -> list[str]:
    return [r["title"] for r in await ctx.db.fetchall("SELECT title FROM praise_sounds ORDER BY added_at")]


async def clear(ctx: AppContext) -> int:
    n = await count(ctx)
    await ctx.db.execute("DELETE FROM praise_sounds")
    return n


async def pick(ctx: AppContext) -> tuple[str, str] | None:
    rows = await ctx.db.fetchall("SELECT file_unique_id, file_id, kind FROM praise_sounds")
    if not rows:
        return None
    last = await ctx.kv.get("state:praise_sound_last")
    choices = [r for r in rows if r["file_unique_id"] != last] or list(rows)
    row = random.choice(choices)
    await ctx.kv.set("state:praise_sound_last", row["file_unique_id"])
    return row["kind"], row["file_id"]
