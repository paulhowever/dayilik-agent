
from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING

from planner.services import assistant, reminders
from planner.services.dispatch import dispatch_reply

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage

REMINDER_LIST_WORDS = ("напоминания", "мои напоминания")


async def chat_text(ctx: AppContext, msg: IncomingMessage, *, quoted: str | None = None) -> None:
    where = {"chat_id": msg.chat_id, "thread_id": msg.thread_id}
    if msg.reply_to_msg_id is not None and await dispatch_reply(ctx, msg, chat=True):
        return
    text = msg.text
    if text.strip().lower() in REMINDER_LIST_WORDS:
        items = await reminders.upcoming(ctx)
        lines = [f"• {reminders.when_text(ctx, due)} — {escape(what)}" for _, due, what in items]
        await ctx.tg.send("\n".join(["⏰ <b>Напоминания</b>", *lines]) if lines else "напоминаний нет",
                          reply_to=msg.msg_id, **where)
        return
    if reminders.wants_reminder(text) and await reminders.handle(ctx, text, reply_to=msg.msg_id, **where):
        return
    await assistant.reply(ctx, text, reply_to=msg.msg_id, quoted=quoted, **where)
