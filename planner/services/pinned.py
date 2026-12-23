"""The owner keeps the week plan in a pinned message that may predate the bot. Edits arrive live, but a
message the bot never saw would stay unknown until the next edit — so it is read at start and every morning
and compared line by line like any edit (no duplicates). Only with plan_source = pin: with board the plan is the
bot's own posts and a pin is not the plan."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING

from planner.services import plan_input

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)


async def sync_pinned(ctx: AppContext) -> bool:
    if ctx.owner.chat_id is None or ctx.owner.id is None or await plan_input.board(ctx):
        return False
    pin = await ctx.tg.get_pinned()
    if pin is None or not pin.message.text:
        return False
    if not ctx.owner.is_owner(pin.author_id):
        return False  # only the owner's plan, never a bot or someone else's pin
    msg = pin.message
    topic = await ctx.topics.role_for(msg.thread_id)
    if topic not in ("summary", "itmo"):
        return False  # a pin elsewhere (General, a glossary) is not the plan: never re-run the plan intake on it
    tz = ctx.clock.tz
    await ctx.intake.handle_edit(replace(
        msg, topic=topic, date=msg.date.astimezone(tz),
        edited_date=msg.edited_date.astimezone(tz) if msg.edited_date else None))
    log.info("pinned message %s checked", msg.msg_id)
    return True
