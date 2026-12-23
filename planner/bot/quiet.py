"""Quiet topics: the bot never posts into the owner's topics (summary and itmo always, plus the setting).

Every outgoing send* request aimed at a quiet topic is redirected to the bot's feed (role `feed`) when it is
bound, else to the bot topic (role `bot`, or General when there is none); the answer to his command typed there
goes to the bot topic (ANSWER_IN_BOT, bot/plan_commands). This sits on the HTTP session, so no
feature or handler can bypass it. Reactions and edits of old messages are left alone. The one exception: a
SendMessage made inside topics.plan_post(role) into that very topic, the board's live plan message.

GroupOutput does the same for the groupmates' chat (GROUP_CHAT_ID): a send there goes out only inside
topics.group_post() (the group feature and services/groupchat set it); anything else is dropped and logged.
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType

from planner.settings import DEFAULT_SETTINGS
from planner.topics import ALWAYS_QUIET, GROUP_POST, PLAN_POST

if TYPE_CHECKING:
    from aiogram import Bot
    from aiogram.methods.base import TelegramMethod

    from planner.context import AppContext

log = logging.getLogger(__name__)
# Set while the owner's command typed in summary or itmo is handled (bot/plan_commands): its answer goes to «бот»,
# like his message there is answered, not to the feed with the bot's own summaries.
ANSWER_IN_BOT: ContextVar[bool] = ContextVar("answer_in_bot", default=False)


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
        return True, await (self.ctx.bot_thread() if ANSWER_IN_BOT.get() else self.ctx.feed_thread())

    async def __call__(self, make_request: NextRequestMiddlewareType, bot: Bot, method: TelegramMethod[Any]) -> Any:
        name = type(method).__name__
        if name.startswith(("Send", "Copy", "Forward")) and hasattr(method, "message_thread_id"):
            chat_id = getattr(method, "chat_id", None)
            allowed = PLAN_POST.get()
            if self.ctx.owner.in_planner(chat_id) and allowed is not None and name == "SendMessage" \
                    and await self.ctx.topics.role_for(getattr(method, "message_thread_id", None)) == allowed:
                log.debug("the plan message of %s goes to its topic", allowed)
            elif self.ctx.owner.in_planner(chat_id):
                redirect, thread = await self.target(method.message_thread_id)
                if redirect:
                    method.message_thread_id = thread
                    if hasattr(method, "reply_parameters"):
                        method.reply_parameters = None  # replies can't cross topics
                    log.debug("%s redirected from a quiet topic", name)
        return await make_request(bot, method)


class GroupPostRefused(RuntimeError):
    """A send to the groupmates' chat from outside the study layer: it never reached Telegram."""


class GroupOutput(BaseRequestMiddleware):
    """Only the study layer posts to the groupmates' chat: sends there outside topics.group_post() are dropped."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    async def __call__(self, make_request: NextRequestMiddlewareType, bot: Bot, method: TelegramMethod[Any]) -> Any:
        name = type(method).__name__
        group = self.ctx.group_chat
        if group is not None and name.startswith(("Send", "Copy", "Forward")) \
                and getattr(method, "chat_id", None) == group and not GROUP_POST.get():
            log.error("%s to the groupmates' chat outside group_post: dropped", name)
            raise GroupPostRefused(f"{name} to the groupmates' chat outside group_post")
        return await make_request(bot, method)
