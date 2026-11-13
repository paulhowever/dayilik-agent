"""Route an incoming text: pending prompts, replies to cards, otherwise intake.

Features (voice transcripts, rhythm answers) call dispatch_text too, so replies work the same way. The replies
themselves live in services/replies (the chat path imports them without importing plan_input back).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from planner.models import IncomingMessage
from planner.services import plan_input
from planner.topics import reads
from planner.services.replies import (  # re-exported for old import paths
    CORE_PENDING, DATE_HINT, TIME_HINT, UNDO_WORDS, PendingHandler, dispatch_reply, handle_date_reply,
    handle_time_reply, mark_handled, reply_to_card,
)

if TYPE_CHECKING:
    from planner.context import AppContext

__all__ = [
    "CORE_PENDING", "DATE_HINT", "TIME_HINT", "UNDO_WORDS", "PendingHandler", "dispatch_edit", "dispatch_reply",
    "dispatch_text", "handle_date_reply", "handle_time_reply", "mark_handled", "reply_to_card",
]


async def dispatch_edit(ctx: AppContext, msg: IncomingMessage) -> None:
    """Edits of commands and of replies to prompts or cards are not planner content: ignore them."""
    if msg.text.lstrip().startswith("/") or not reads(msg.topic):
        return
    handled = await ctx.db.fetchone(
        "SELECT 1 FROM handled_replies WHERE chat_id = ? AND msg_id = ?", (msg.chat_id, msg.msg_id)
    )
    if handled is not None:
        return
    if msg.reply_to_msg_id is not None:
        if await ctx.pending.get(msg.chat_id, msg.reply_to_msg_id) is not None:
            return
        if await ctx.cards_repo.by_message(msg.chat_id, msg.reply_to_msg_id) is not None:
            return
    if await plan_input.takes(ctx, msg) and await plan_input.on_edit(ctx, msg):
        return
    await ctx.intake.handle_edit(msg)


async def dispatch_text(ctx: AppContext, msg: IncomingMessage) -> None:
    if not reads(msg.topic):  # not even a reply to a card there: the bot does not read it, work, me...
        return
    if await dispatch_reply(ctx, msg):
        return
    if await plan_input.takes(ctx, msg):  # plan_source board: his message in itmo is input, as in «бот»
        await plan_input.on_new(ctx, msg)
        return
    await ctx.intake.handle_message(msg)
