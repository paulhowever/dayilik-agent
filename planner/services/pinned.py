
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from planner.bot.convert import resolve_topic, to_incoming

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)


async def sync_pinned(ctx: AppContext) -> bool:
    if ctx.chat_id is None or ctx.settings.owner_id is None:
        return False
    message = await ctx.tg.get_pinned()
    if message is None or not (message.text or message.caption):
        return False
    if message.from_user is None or message.from_user.id != ctx.settings.owner_id:
        return False
    topic = await resolve_topic(ctx, message)
    if topic not in ("summary", "itmo"):
        return False
    await ctx.intake.handle_edit(to_incoming(message, topic=topic, tz=ctx.clock.tz))
    log.info("pinned message %s checked", message.message_id)
    return True
