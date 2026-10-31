
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from dataclasses import replace

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)


async def sync_pinned(ctx: AppContext) -> bool:
    if ctx.chat_id is None or ctx.settings.owner_id is None:
        return False
    pin = await ctx.tg.get_pinned()
    if pin is None or not pin.message.text:
        return False
    if pin.author_id != ctx.settings.owner_id:
        return False
    msg = pin.message
    topic = await ctx.topics.role_for(msg.thread_id)
    if topic not in ("summary", "itmo"):
        return False
    tz = ctx.clock.tz
    await ctx.intake.handle_edit(replace(
        msg, topic=topic, date=msg.date.astimezone(tz),
        edited_date=msg.edited_date.astimezone(tz) if msg.edited_date else None))
    log.info("pinned message %s checked", msg.msg_id)
    return True
