
from __future__ import annotations

import asyncio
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
KEPT = "state:plan_input_kept"  # "chat:msg" of his messages that stay even when recorded (an unseen one's edit)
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


def _links_lock(ctx: AppContext) -> asyncio.Lock:
    return ctx.extras.setdefault("plan_input_lock", asyncio.Lock())  # two messages at once: neither link is lost


async def link(ctx: AppContext, chat_id: int, msg_id: int, quote_id: int, *, keep: bool = False) -> None:
    key = _key(chat_id, msg_id)
    async with _links_lock(ctx):
        links = dict(await ctx.kv.get(STATE) or {})
        links.pop(key, None)
        links[key] = quote_id
        await ctx.kv.set(STATE, dict(list(links.items())[-KEEP:]))
        if keep:
            kept = [k for k in await ctx.kv.get(KEPT) or [] if k != key]
            await ctx.kv.set(KEPT, [*kept, key][-KEEP:])


async def source_of(ctx: AppContext, chat_id: int, quote_id: int) -> int | None:
    """His message in summary or itmo that the quote stands for, when it is to be deleted once recorded."""
    kept = set(await ctx.kv.get(KEPT) or [])
    for key, found in (await ctx.kv.get(STATE) or {}).items():
        chat, _, msg_id = key.partition(":")
        if int(found) == quote_id and chat == str(chat_id) and key not in kept:
            return int(msg_id)
    return None


async def quote_of(ctx: AppContext, chat_id: int, msg_id: int) -> int | None:
    found = (await ctx.kv.get(STATE) or {}).get(_key(chat_id, msg_id))
    return int(found) if found is not None else None


async def _as_chat(ctx: AppContext, msg: IncomingMessage, quote_id: int) -> IncomingMessage:
    """His message as the quote in «бот»: what the chat path records, answers and replies to."""
    return replace(msg, msg_id=quote_id, thread_id=await ctx.bot_thread(), topic="bot", reply_to_msg_id=None)


async def _recorded(ctx: AppContext, chat_id: int, quote_id: int) -> bool:
    return any(i.is_open for i in await ctx.items.by_source(chat_id, quote_id))


async def _delete(ctx: AppContext, chat_id: int, msg_id: int) -> None:
    try:
        await ctx.tg.delete(msg_id, chat_id=chat_id)
    except Exception:  # no right to delete, a network error: the receipt is out, his message just stays
        log.warning("message %s in %s not deleted", msg_id, chat_id, exc_info=True)


async def on_recorded(ctx: AppContext, chat_id: int, quote_id: int) -> None:
    """A quote's news recorded later («📌 В план» under its answer): his message goes now."""
    msg_id = await source_of(ctx, chat_id, quote_id)
    if msg_id is not None:
        await _delete(ctx, chat_id, msg_id)


async def on_new(ctx: AppContext, msg: IncomingMessage, *, delete: bool = True) -> None:
    """Quote, the chat path, then delete his message after a receipt (delete=False: an edit of a message the bot
    never saw — it stays) or 🤔 on it."""
    from planner.services.assistant import written_in
    from planner.services.chat import chat_text

    quote_id = await ctx.tg.send(quote_text(msg), thread_id=await ctx.bot_thread(), chat_id=msg.chat_id)
    await link(ctx, msg.chat_id, msg.msg_id, quote_id, keep=not delete)
    try:
        with written_in(msg.topic):
            await chat_text(ctx, await _as_chat(ctx, msg, quote_id))
    except Exception:
        await ctx.tg.react(msg.msg_id, FAILED, chat_id=msg.chat_id)
        raise
    if not await _recorded(ctx, msg.chat_id, quote_id):
        await ctx.tg.react(msg.msg_id, FAILED, chat_id=msg.chat_id)
        return
    if delete:
        await _delete(ctx, msg.chat_id, msg.msg_id)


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
