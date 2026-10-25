
from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.features.links.common import item_title_html
from planner.models import Item, ItemStatus, ItemType
from planner.text.dates import fmt_day

if TYPE_CHECKING:
    from planner.context import AppContext

ROLE = "me"
MIN_AGE = timedelta(weeks=3)
REVIEW_PAUSE = timedelta(weeks=8)
PER_REVIEW = 2
DECISIONS = {"keep": "…", "task": "…", "drop": "…"}
BUTTONS = (("…", "keep"), ("…", "task"), ("…", "drop"))


async def pick_notes(ctx: AppContext, limit: int = PER_REVIEW) -> list[Item]:
    now = ctx.clock.now()
    rows = await ctx.db.fetchall(
        "SELECT items.* FROM items LEFT JOIN me_reviews r ON r.item_id = items.id"
        " WHERE items.type = 'note' AND items.topic = ? AND items.status IN ('proposed', 'active')"
        " AND items.created_at < ? AND (r.reviewed_at IS NULL OR r.reviewed_at < ?)"
        " ORDER BY items.created_at, items.id LIMIT ?",
        (ROLE, (now - MIN_AGE).isoformat(), (now - REVIEW_PAUSE).isoformat(), limit),
    )
    return [Item.from_row(r) for r in rows]


def render(items: list[Item], decisions: dict[int, str | None], today) -> tuple[str, InlineKeyboardMarkup | None]:  # noqa: ANN001
    many = len(items) > 1
    lines = ["…", ""]
    rows: list[list[InlineKeyboardButton]] = []
    for n, item in enumerate(items, 1):
        assert item.id is not None
        created = fmt_day(item.created_at, today) if item.created_at else ""
        line = f"{n}. {item_title_html(item, limit=200)}" if many else f"{item_title_html(item, limit=200)}"
        line += f" · {created}" if created else ""
        decision = decisions.get(item.id)
        if decision:
            line += f" — {DECISIONS.get(decision, decision)}"
        else:
            prefix = f"{n} · " if many else ""
            rows.append([InlineKeyboardButton(text=prefix + label, callback_data=f"l:me:{action}:{item.id}")
                         for label, action in BUTTONS])
        lines.append(line)
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def review_job(ctx: AppContext) -> int | None:
    notes = await pick_notes(ctx)
    if not notes:
        return None
    text, kb = render(notes, {}, ctx.clock.today())
    msg_id = await ctx.notifier.send("me_review", text, topic=ROLE, kb=kb, mute_topic=ROLE)
    if msg_id is None:
        return None
    now = ctx.clock.now().isoformat()
    await ctx.db.executemany(
        "INSERT INTO me_reviews (item_id, reviewed_at, msg_id, decision) VALUES (?, ?, ?, NULL)"
        " ON CONFLICT (item_id) DO UPDATE SET reviewed_at = excluded.reviewed_at, msg_id = excluded.msg_id,"
        " decision = NULL",
        [(n.id, now, msg_id) for n in notes],
    )
    return msg_id


async def _rerender(ctx: AppContext, msg_id: int, chat_id: int | None) -> None:
    rows = await ctx.db.fetchall("SELECT item_id, decision FROM me_reviews WHERE msg_id = ? ORDER BY item_id",
                                 (msg_id,))
    items = [i for r in rows if (i := await ctx.items.get(r["item_id"])) is not None]
    if not items:
        return
    text, kb = render(items, {r["item_id"]: r["decision"] for r in rows}, ctx.clock.today())
    await ctx.tg.edit(msg_id, text, kb=kb, chat_id=chat_id)


async def review_action(ctx: AppContext, action: str, item_id: int, *, chat_id: int | None = None) -> str:
    item = await ctx.items.get(item_id)
    if item is None or action not in DECISIONS:
        return "…"
    if action == "task":
        changes: dict[str, object] = {"type": ItemType.TASK}
        if item.status == ItemStatus.PROPOSED:
            changes["status"] = ItemStatus.ACTIVE
        await ctx.actions.update(item_id, action="me_to_task", **changes)
        toast = "…"
    elif action == "drop":
        await ctx.actions.drop(item_id)
        toast = "…"
    else:
        toast = "Оставил"
    now = ctx.clock.now().isoformat()
    await ctx.db.execute(
        "INSERT INTO me_reviews (item_id, reviewed_at, decision) VALUES (?, ?, ?)"
        " ON CONFLICT (item_id) DO UPDATE SET decision = excluded.decision",
        (item_id, now, action),
    )
    msg_id = await ctx.db.fetchval("SELECT msg_id FROM me_reviews WHERE item_id = ?", (item_id,))
    if msg_id:
        await _rerender(ctx, int(msg_id), chat_id)
    return toast
