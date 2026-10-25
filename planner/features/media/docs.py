
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime
from html import escape
from typing import TYPE_CHECKING

from planner.text.links import message_link

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.features.media.files import FileRef
    from planner.models import IncomingMessage

SCHEMA = """
CREATE TABLE IF NOT EXISTS docs_index (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    thread_id INTEGER,
    file_name TEXT NOT NULL,
    mime TEXT,
    tags TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (chat_id, msg_id)
);
"""

MAX_RESULTS = 10
NAME_LIMIT = 80
KIND_LABELS = {"photo": "фото", "voice": "…", "video_note": "…", "document": "файл"}
_HASHTAG_RE = re.compile(r"#([\w\-]+)")


@dataclass(frozen=True)
class DocEntry:
    chat_id: int
    msg_id: int
    thread_id: int | None
    file_name: str
    tags: list[str]
    created_at: datetime


def hashtags(text: str | None) -> list[str]:
    seen: list[str] = []
    for tag in _HASHTAG_RE.findall(text or ""):
        tag = tag.casefold()
        if tag not in seen:
            seen.append(tag)
    return seen


async def _store(ctx: AppContext, msg: IncomingMessage, name: str, mime: str | None, tags: list[str]) -> None:
    await ctx.db.execute(
        "INSERT INTO docs_index (chat_id, msg_id, thread_id, file_name, mime, tags, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (chat_id, msg_id) DO UPDATE SET"
        " file_name = excluded.file_name, mime = excluded.mime, tags = excluded.tags",
        (msg.chat_id, msg.msg_id, msg.thread_id, name[:NAME_LIMIT], mime, " ".join(tags),
         ctx.clock.local(msg.date).isoformat()),
    )


async def index_file(ctx: AppContext, msg: IncomingMessage, file: FileRef) -> None:
    name = file.name or f"{KIND_LABELS.get(file.kind, '…')} {ctx.clock.local(msg.date):%d.%m.%Y}"
    await _store(ctx, msg, name, file.mime, hashtags(msg.text))
    await ctx.messages.upsert(replace(msg, text="", struck=[]))


async def index_text(ctx: AppContext, msg: IncomingMessage) -> bool:
    tags = hashtags(msg.text)
    if not tags:
        return False
    first = next((ln for ln in msg.text.splitlines() if ln.strip()), "")
    name = " ".join(_HASHTAG_RE.sub(" ", first).split()) or "заметка"
    await _store(ctx, msg, name, "text/plain", tags)
    return True


async def update_tags(ctx: AppContext, chat_id: int, msg_id: int, caption: str | None) -> bool:
    row = await ctx.db.fetchone("SELECT id FROM docs_index WHERE chat_id = ? AND msg_id = ?", (chat_id, msg_id))
    if row is None:
        return False
    await ctx.db.execute("UPDATE docs_index SET tags = ? WHERE id = ?", (" ".join(hashtags(caption)), row["id"]))
    return True


async def search(ctx: AppContext, query: str, limit: int = MAX_RESULTS) -> list[DocEntry]:
    words = [w.lstrip("#").casefold() for w in query.split() if w.lstrip("#")]
    found: list[DocEntry] = []
    for row in await ctx.db.fetchall("SELECT * FROM docs_index ORDER BY created_at DESC, id DESC"):
        haystack = f"{row['file_name']} {row['tags']}".casefold()
        if all(w in haystack for w in words):
            found.append(DocEntry(row["chat_id"], row["msg_id"], row["thread_id"], row["file_name"],
                                  row["tags"].split(), datetime.fromisoformat(row["created_at"])))
            if len(found) >= limit:
                break
    return found


def render(entries: list[DocEntry], query: str) -> str:
    if not entries:
        if query.strip():
            return f"…{escape(query.strip())}»."
        return "…"
    head = f"…{escape(query.strip())}»:" if query.strip() else "…"
    lines = [head]
    for e in entries:
        link = message_link(e.chat_id, e.msg_id, e.thread_id)
        tags = " ".join(f"#{escape(t)}" for t in e.tags)
        lines.append(f"📎 <a href=\"{escape(link)}\">{escape(e.file_name)}</a>"
                     + (f" {tags}" if tags else "") + f" · {e.created_at:%d.%m.%Y}")
    return "\n".join(lines)


async def doc_command(ctx: AppContext, query: str) -> str:
    return render(await search(ctx, query), query)
