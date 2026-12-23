"""A message in the chat with the bot (the «бот» topic, the feed or the private chat).

Typed text and short voice messages (their transcript) take the same path: a reply to the bot's prompt or to a
receipt, the list of reminders, a new reminder, otherwise the chat model — whose same call may record news in the
plan (services/capture, setting asks_capture).
"""

from __future__ import annotations

from contextlib import suppress
from html import escape
from typing import TYPE_CHECKING

from planner.services import assistant, capture_edits, chat_actions, reminders
from planner.services.replies import dispatch_reply

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage

FORWARDED = "Переслано: "  # the dialog memory's mark of a forward: not his own words
OWN_WORDS = "chat:own_words"  # ctx.extras, features/memory's: told of each message he typed himself that becomes a turn
REMINDER_LIST_WORDS = ("напоминания", "мои напоминания")


def _typed(msg: IncomingMessage) -> bool:
    """His own typed text: no forward, voice, file or caption. A new kind of message is not it until listed here."""
    return msg.kind == "text" and msg.forward_from is None and msg.transcript is None and msg.file_name is None


async def chat_text(ctx: AppContext, msg: IncomingMessage, *, quoted: str | None = None,
                    said: str | None = None) -> None:
    """quoted: the text of the message this one replies to (not the topic's root), for the model's context. said: what
    the dialog memory keeps of the message instead of its text (a table: one line about the file)."""
    where = {"chat_id": msg.chat_id, "thread_id": msg.thread_id}
    if msg.reply_to_msg_id is None and (dated := await chat_actions.date_answer(ctx, msg.text)) is not None:
        await assistant.date_reply(ctx, msg.text, dated, reply_to=msg.msg_id, **where)
        return  # «на 27е» after «на какое число?»: the move, no model
    if msg.reply_to_msg_id is not None:
        await chat_actions.end_ask(ctx)
    if msg.reply_to_msg_id is not None and (await dispatch_reply(ctx, msg, chat=True)
                                            or await capture_edits.on_reply(ctx, msg)):
        return  # a time on «Время», a day and a time on «Собес», «пт» on a receipt: the handler, not the model
    if (await ctx.intake.route(msg))[1]:
        return  # a feature's own message by code (a trainee's workout mark, the coach feature): no model
    text = msg.text
    said_level = chat_actions.level.asked(text)  # «отчёт теперь важный»: a card, no model; no such deed: talk
    if said_level is not None and (card := await chat_actions.level.card(ctx, *said_level)) is not None:
        await ctx.tg.send(card[0], reply_to=msg.msg_id, kb=card[1], **where)
        return
    if (when := chat_actions.level.asks_important(text)) is not None:  # «что важного на неделе?»: by code
        await ctx.tg.send(await chat_actions.level.important_text(ctx, when), reply_to=msg.msg_id, **where)
        return
    if text.strip().lower() in REMINDER_LIST_WORDS:
        items = await reminders.upcoming(ctx)
        lines = [f"• {reminders.when_text(ctx, due)} — {escape(what)}" for _, due, what in items]
        await ctx.tg.send("\n".join(["⏰ <b>Напоминания</b>", *lines]) if lines else "напоминаний нет",
                          reply_to=msg.msg_id, **where)
        return
    if reminders.wants_reminder(text) and await reminders.handle(ctx, text, reply_to=msg.msg_id, msg=msg, **where):
        return
    if msg.forward_from is not None:  # the memory only: the model and the capture get the text as it is
        said = FORWARDED + (said or text)
    own = ctx.extras.get(OWN_WORDS)
    if own is not None and said is None and _typed(msg):
        with suppress(Exception):  # a mark not kept: the words are not learnt from, the answer goes all the same
            await own(ctx, msg)
    await assistant.reply(ctx, text, reply_to=msg.msg_id, quoted=quoted, msg=msg, said=said, **where)
