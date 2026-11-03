
from __future__ import annotations

import logging
from dataclasses import replace
from html import escape
from typing import TYPE_CHECKING

from planner.text.glossary import is_glossary_message
from planner.text.ru import clip
from planner.topics import HARD_QUIET

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage

log = logging.getLogger(__name__)

STATE = "state:plan_input"
KEEP = 200
QUOTE_CHARS = 3500
FAILED = "🤔"


async def board(ctx: AppContext) -> bool:
    return await ctx.kv.get("plan_source") == "board"


async def takes(ctx: AppContext, msg: IncomingMessage) -> bool:
    """His message in summary or itmo of the planner group while the plan is the bot's; never the glossary."""
    if msg.topic not in HARD_QUIET or not ctx.owner.in_planner(msg.chat_id) or not await board(ctx):
        return False
    if msg.topic == "itmo" and is_glossary_message(msg.text):
        return False
    return await ctx.kv.get("glossary_msg_id") != msg.msg_id


def quote_text(msg: IncomingMessage) -> str:
    return f"✍️ <i>из {escape(msg.topic or '')}</i>\n<blockquote>{escape(clip(msg.text, QUOTE_CHARS))}</blockquote>"


def _key(chat_id: int, msg_id: int) -> str:
    return f"{chat_id}:{msg_id}"


async def link(ctx: AppContext, chat_id: int, msg_id: int, quote_id: int) -> None:
    links = dict(await ctx.kv.get(STATE) or {})
    links.pop(_key(chat_id, msg_id), None)
    links[_key(chat_id, msg_id)] = quote_id
    await ctx.kv.set(STATE, dict(list(links.items())[-KEEP:]))


async def quote_of(ctx: AppContext, chat_id: int, msg_id: int) -> int | None:
    found = (await ctx.kv.get(STATE) or {}).get(_key(chat_id, msg_id))
    return int(found) if found is not None else None


async def _as_chat(ctx: AppContext, msg: IncomingMessage, quote_id: int) -> IncomingMessage:
    """His message as the quote in «бот»: what the chat path records, answers and replies to."""
    return replace(msg, msg_id=quote_id, thread_id=await ctx.bot_thread(), topic="bot", reply_to_msg_id=None)


async def _recorded(ctx: AppContext, chat_id: int, quote_id: int) -> bool:
    row = await ctx.db.fetchone("SELECT state, bot_msg_id FROM captures WHERE chat_id = ? AND src_msg_id = ?"
                                " ORDER BY id DESC LIMIT 1", (chat_id, quote_id))
    return row is not None and row["state"] == "recorded" and row["bot_msg_id"] is not None


async def on_new(ctx: AppContext, msg: IncomingMessage, *, delete: bool = True) -> None:
    """Quote, the chat path, then delete his message after a receipt (delete=False: an edit of a message the bot
    never saw — it stays) or 🤔 on it."""
    from planner.services.assistant import written_in
    from planner.services.chat import chat_text

    quote_id = await ctx.tg.send(quote_text(msg), thread_id=await ctx.bot_thread(), chat_id=msg.chat_id)
    await link(ctx, msg.chat_id, msg.msg_id, quote_id)
    try:
        with written_in(msg.topic):
            await chat_text(ctx, await _as_chat(ctx, msg, quote_id))
    except Exception:
        await ctx.tg.react(msg.msg_id, FAILED, chat_id=msg.chat_id)
        raise
    if not await _recorded(ctx, msg.chat_id, quote_id):
        await ctx.tg.react(msg.msg_id, FAILED, chat_id=msg.chat_id)
        return
    if not delete:
        return
    try:
        await ctx.tg.delete(msg.msg_id, chat_id=msg.chat_id)
    except Exception:  # no right to delete, a network error: the receipt is out, his message just stays
        log.warning("message %s in %s not deleted", msg.msg_id, msg.topic, exc_info=True)


async def on_edit(ctx: AppContext, msg: IncomingMessage) -> bool:
    """An edit in summary or itmo: of a quoted message — its quote and receipt follow (services/capture_edits); of
    an old plan message the bot keeps — False, the intake edits it line by line; of one the bot never saw — input,
    kept."""
    from planner.services import capture_edits

    quote_id = await quote_of(ctx, msg.chat_id, msg.msg_id)
    if quote_id is not None:
        try:
            await ctx.tg.edit(quote_id, quote_text(msg), chat_id=msg.chat_id)
        except LookupError:
            log.info("quote %s is gone, not edited", quote_id)
        with_topic = await _as_chat(ctx, msg, quote_id)
        await capture_edits.on_edit(ctx, with_topic)
        return True
    if await ctx.messages.get(msg.chat_id, msg.msg_id) is not None:
        return False
    await on_new(ctx, msg, delete=False)
    return True
