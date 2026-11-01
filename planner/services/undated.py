
from __future__ import annotations

from datetime import timedelta
from html import escape
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.models import Item, ItemStatus
from planner.text.ru import clip

if TYPE_CHECKING:
    from planner.context import AppContext

MIN_AGE = timedelta(days=7)
KEEP_PAUSE = timedelta(weeks=4)
PER_REVIEW = 8
TITLE_CHARS = 80
HEAD = "…"
DECISIONS = {"drop": "…", "keep": "…"}
TOASTS = {"drop": "…", "keep": "Оставил"}


async def pick(ctx: AppContext, limit: int = PER_REVIEW) -> list[Item]:
    now = ctx.clock.now()
    rows = await ctx.db.fetchall(
        "SELECT items.* FROM items LEFT JOIN undated_reviews r ON r.item_id = items.id"
        " WHERE items.status = 'active' AND items.start_at IS NULL AND items.type != 'note'"
        " AND COALESCE(json_extract(items.meta, '$.rrule'), '') = '' AND items.created_at < ?"
        " AND EXISTS (SELECT 1 FROM captures c WHERE c.state = 'recorded' AND c.chat_id = items.source_chat_id"
        "             AND c.src_msg_id = items.source_msg_id)"
        " AND NOT (COALESCE(r.decision, '') = 'keep' AND r.reviewed_at >= ?)"
        " ORDER BY items.created_at, items.id LIMIT ?",
        ((now - MIN_AGE).isoformat(), (now - KEEP_PAUSE).isoformat(), limit),
    )
    return [Item.from_row(r) for r in rows]


def render(ctx: AppContext, items: list[Item], decisions: dict[int, str | None]
           ) -> tuple[str, InlineKeyboardMarkup | None]:
    lines = [HEAD, ""]
    rows: list[list[InlineKeyboardButton]] = []
    for n, item in enumerate(items, 1):
        assert item.id is not None
        since = f"…{ctx.clock.local(item.created_at):%d.%m}" if item.created_at else ""
        line = f"{n}. {escape(clip(item.title, TITLE_CHARS, squash=True))}{since}"
        decision = decisions.get(item.id)
        if decision:
            line += f" — {DECISIONS.get(decision, decision)}"
        else:
            rows.append([InlineKeyboardButton(text=f"{n}…", callback_data=f"ud:drop:{item.id}"),
                         InlineKeyboardButton(text=f"{n}…", callback_data=f"ud:keep:{item.id}")])
        lines.append(line)
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def review_job(ctx: AppContext) -> int | None:
    if not await ctx.kv.get("undated_review") or not await ctx.kv.get("asks_capture"):
        return None
    items = await pick(ctx)
    if not items:
        return None
    text, kb = render(ctx, items, {})
    msg_id = await ctx.notifier.send("undated", text, topic="feed", kb=kb)
    if msg_id is None:
        return None
    now = ctx.clock.now().isoformat()
    await ctx.db.executemany(
        "INSERT INTO undated_reviews (item_id, reviewed_at, msg_id, decision) VALUES (?, ?, ?, NULL)"
        " ON CONFLICT (item_id) DO UPDATE SET reviewed_at = excluded.reviewed_at, msg_id = excluded.msg_id,"
        " decision = NULL",
        [(i.id, now, msg_id) for i in items],
    )
    return msg_id


async def press(ctx: AppContext, data: str, *, chat_id: int | None = None) -> str:
    parts = data.split(":")
    if len(parts) != 3 or parts[1] not in DECISIONS or not parts[2].isdigit():
        return "Устарело"
    action, item_id = parts[1], int(parts[2])
    row = await ctx.db.fetchone("SELECT msg_id, decision FROM undated_reviews WHERE item_id = ?", (item_id,))
    item = await ctx.items.get(item_id)
    if row is None or item is None:
        return "Устарело"
    if row["decision"]:
        return "…"
    if action == "drop" and item.status == ItemStatus.ACTIVE:
        await ctx.actions.drop(item_id)
    await ctx.db.execute("UPDATE undated_reviews SET decision = ?, reviewed_at = ? WHERE item_id = ?",
                         (action, ctx.clock.now().isoformat(), item_id))
    if row["msg_id"]:
        await _rerender(ctx, int(row["msg_id"]), chat_id)
    return TOASTS[action]


async def _rerender(ctx: AppContext, msg_id: int, chat_id: int | None) -> None:
    rows = await ctx.db.fetchall("SELECT item_id, decision FROM undated_reviews WHERE msg_id = ?", (msg_id,))
    items = [i for r in rows if (i := await ctx.items.get(r["item_id"])) is not None]
    items.sort(key=lambda i: (i.created_at or ctx.clock.now(), i.id or 0))
    if not items:
        return
    text, kb = render(ctx, items, {r["item_id"]: r["decision"] for r in rows})
    try:
        await ctx.tg.edit(msg_id, text, kb=kb, chat_id=chat_id)
    except LookupError:
        pass
