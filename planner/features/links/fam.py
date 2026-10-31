"""fam: birthdays become yearly all-day events with a two-week reminder; Yandex Market links -> wishlist."""

from __future__ import annotations

import re
from datetime import datetime, time
from html import escape
from typing import TYPE_CHECKING

from planner.features.links.common import is_only_noise, linked, strip_links
from planner.models import IncomingMessage, Item, ItemStatus, ItemType
from planner.services.bus import ItemEvent
from planner.text.dates import fmt_day

if TYPE_CHECKING:
    from planner.context import AppContext

ROLE = "fam"
# «и др.» is «and others», not a birthday
BIRTHDAY_RE = re.compile(r"(?<!\w)(?:(?<!\bи )др|д\.р\.|днюха|день рождения|дня рождения|birthday|bday)(?!\w)",
                         re.IGNORECASE)
BIRTHDAY_EVENTS = frozenset({"create", "accept", "update", "edit", "set_date", "reopen"})
BIRTHDAY_ACTION = "birthday"
# Relative to the all-day start (00:00): 09:00 fourteen days before, and 09:00 on the day.
BIRTHDAY_ALARMS = ["-P13DT15H", "PT9H"]
MARKET_RE = re.compile(
    r"(?:https?://)?(?<![\w.-])(?:(?:[\w-]+\.)*market\.yandex\.ru|ya\.cc/m)(?:/[^\s<>\"']*)?", re.IGNORECASE
)
WISHLIST_LIMIT = 30


def is_birthday(item: Item) -> bool:
    return item.topic == ROLE and bool(BIRTHDAY_RE.search(item.title))


async def on_item_event(ctx: AppContext, event: ItemEvent) -> None:
    """A dated birthday in fam becomes a yearly all-day event (once: the rrule marks it as converted)."""
    item = event.item
    if event.kind not in BIRTHDAY_EVENTS or item.id is None or item.start_at is None:
        return
    if not is_birthday(item) or item.meta.get("rrule") or item.status in (ItemStatus.DONE, ItemStatus.DROPPED):
        return
    day = ctx.clock.local(item.start_at).date()
    # Actions.update cannot change meta (Item.copy always passes its own meta), so save inside a group.
    async with ctx.actions.group(BIRTHDAY_ACTION, actor="bot", group_id=event.group_id) as g:
        current = await ctx.actions.get(item.id)
        changed = current.copy(type=ItemType.EVENT, all_day=True, end_at=None,
                               start_at=datetime.combine(day, time(), tzinfo=ctx.clock.tz))
        changed.meta.update(rrule="FREQ=YEARLY", alarms=list(BIRTHDAY_ALARMS))
        await g.save(current, changed)


# --- wishlist -----------------------------------------------------------------------


async def handle_market(ctx: AppContext, msg: IncomingMessage) -> bool:
    """Save Market links with the rest of the message as a note. True = the message was only links."""
    matches = list(MARKET_RE.finditer(msg.text or ""))
    if not matches:
        return False
    note = strip_links(msg.text, [m.span() for m in matches])
    now = ctx.clock.now().isoformat()
    added = 0
    for m in matches:
        url = m.group(0)
        if not url.lower().startswith("http"):
            url = "https://" + url
        exists = await ctx.db.fetchval("SELECT id FROM wishlist WHERE url = ?", (url,))
        if exists:
            if note:
                await ctx.db.execute("UPDATE wishlist SET note = ? WHERE id = ?", (note, exists))
            continue
        await ctx.db.execute(
            "INSERT INTO wishlist (url, note, source_chat_id, source_msg_id, source_thread_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (url, note or None, msg.chat_id, msg.msg_id, msg.thread_id, now),
        )
        added += 1
    if added and msg.edited_date is None:  # a reaction, not a reply: the bot writes only in «бот»
        await ctx.tg.react(msg.msg_id, "🎉", chat_id=msg.chat_id)
    return is_only_noise(note)


async def wishlist_text(ctx: AppContext) -> str:
    rows = await ctx.db.fetchall(
        "SELECT url, note, created_at FROM wishlist ORDER BY created_at DESC, id DESC LIMIT ?", (WISHLIST_LIMIT,)
    )
    if not rows:
        return "🎁 Вишлист пуст: пришли ссылку Яндекс Маркета в fam."
    today = ctx.clock.today()
    lines = ["🎁 <b>Вишлист</b>"]
    for row in rows:
        note = row["note"] or "ссылка"
        if len(note) > 80:
            note = note[:79] + "…"
        added = fmt_day(datetime.fromisoformat(row["created_at"]), today)
        lines.append(f"• {linked(note, row['url'])} · {escape(added)}")
    return "\n".join(lines)
