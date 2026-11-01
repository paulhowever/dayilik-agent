
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType

from planner.repo.misc import DEFAULT_SETTINGS
from planner.topics import ALWAYS_QUIET, PLAN_POST

if TYPE_CHECKING:
    from aiogram import Bot
    from aiogram.methods.base import TelegramMethod

    from planner.context import AppContext

log = logging.getLogger(__name__)


class QuietTopics(BaseRequestMiddleware):
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    async def target(self, thread_id: int | None) -> tuple[bool, int | None]:
        """(redirect?, new thread id) for a send aimed at thread_id."""
        raw = await self.ctx.kv.get("quiet_topics")
        if isinstance(raw, list) and all(isinstance(r, str) for r in raw):
            quiet = set(raw)
        else:  # a broken value must never open summary/itmo: fall back to the default list
            log.warning("quiet_topics is not a list of roles (%s): using the default", type(raw).__name__)
            quiet = set(DEFAULT_SETTINGS["quiet_topics"])
        quiet |= ALWAYS_QUIET
        role = await self.ctx.topics.role_for(thread_id)
        if role not in quiet:
            return False, thread_id
        return True, await self.ctx.topics.feed_thread(await self.ctx.kv.get("bot_topic") or "bot")

    async def __call__(self, make_request: NextRequestMiddlewareType, bot: Bot, method: TelegramMethod[Any]) -> Any:
        name = type(method).__name__
        if name.startswith(("Send", "Copy", "Forward")) and hasattr(method, "message_thread_id"):
            chat_id = getattr(method, "chat_id", None)
            allowed = PLAN_POST.get()
            if chat_id == self.ctx.chat_id and allowed is not None and name == "SendMessage" \
                    and await self.ctx.topics.role_for(getattr(method, "message_thread_id", None)) == allowed:
                log.debug("the plan message of %s goes to its topic", allowed)
            elif chat_id == self.ctx.chat_id:
                redirect, thread = await self.target(method.message_thread_id)
                if redirect:
                    method.message_thread_id = thread
                    if hasattr(method, "reply_parameters"):
                        method.reply_parameters = None  # replies can't cross topics
                    log.debug("%s redirected from a quiet topic", name)
        return await make_request(bot, method)
