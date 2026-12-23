"""The owner's message in itmo when the plan is the bot's (setting plan_source = board): input, the same as a
message in «бот». summary he only reads: with the board its updates reach
no handler (bot/usage.IgnoredTopics), so `takes` sees itmo only.

The text goes to «бот» first, as a quote (the bot's own message there), and the chat path runs on that quote as
if he had written it in «бот»: the assistant, the capture with its receipt and «Не то», the actions with «Да».
The items are the quote's, so nothing hangs on his message, and the text is safe in «бот» before anything else
happens. Once a receipt of what was recorded is out, his message is deleted: the topic keeps only the bot's plan
message. Anything else (an answer,
«Да / Нет», «📌 В план», a failure) leaves it where it is, with 🤔; a press of «📌 В план» that records takes it away
then.

An old plan message — one the bot already keeps (a line snapshot, the glossary) — is edited line by line as before
(services/intake); a glossary written in itmo is still the glossary. In plan_source = pin none of this runs.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import datetime, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from planner.text.glossary import is_glossary_message
from planner.text.ru import clip
from planner.topics import HARD_QUIET

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage

log = logging.getLogger(__name__)

STATE = "state:plan_input"  # "chat:msg" of his message -> {"q": the quote's id, "at": when}: an edit follows it
KEPT = "state:plan_input_kept"  # "chat:msg" of his messages that stay even when recorded (an unseen one's edit)
KEEP_DAYS = 14  # an edit of a message up to two weeks old still finds its quote, however many came since
MAX_LINKS = 5000  # a bound on the kv value only, far above two weeks of his messages
MAX_KEPT_RECEIPTS = 100
QUOTE_CHARS = 3500
FAILED = "🤔"


async def board(ctx: AppContext) -> bool:
    """The plan is the bot's posts (plan_source = board), not the pinned messages. Never without a planner group
    (solo, a guest): there are no summary and itmo posts there, so the board would show the plan nowhere."""
    return ctx.owner.chat_id is not None and await ctx.kv.get("plan_source") == "board"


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


def _quote(value: Any) -> int:
    """A link's quote id: {"q": id, "at": …}, or a bare id of the old shape."""
    return int(value["q"]) if isinstance(value, dict) else int(value)


def _fresh(ctx: AppContext, value: Any) -> bool:
    if not isinstance(value, dict) or not value.get("at"):
        return True  # the old shape: rewritten with today's date, it ages from now
    return ctx.clock.now() - datetime.fromisoformat(str(value["at"])) < timedelta(days=KEEP_DAYS)


async def link(ctx: AppContext, chat_id: int, msg_id: int, quote_id: int, *, keep: bool = False) -> None:
    """keep: his message stays even once its news is recorded. Links older than KEEP_DAYS go."""
    key = _key(chat_id, msg_id)
    now = ctx.clock.now().isoformat()
    async with _links_lock(ctx):
        old = dict(await ctx.kv.get(STATE) or {})
        old.pop(key, None)
        links = {k: v if isinstance(v, dict) else {"q": int(v), "at": now}
                 for k, v in old.items() if _fresh(ctx, v)}
        links[key] = {"q": quote_id, "at": now}
        await ctx.kv.set(STATE, dict(list(links.items())[-MAX_LINKS:]))
        kept = [k for k in await ctx.kv.get(KEPT) or [] if k != key and k in links]
        if keep:
            kept.append(key)
        await ctx.kv.set(KEPT, kept)


async def source_of(ctx: AppContext, chat_id: int, quote_id: int) -> int | None:
    """His message in summary or itmo that the quote stands for, when it is to be deleted once recorded."""
    kept = set(await ctx.kv.get(KEPT) or [])
    for key, found in (await ctx.kv.get(STATE) or {}).items():
        chat, _, msg_id = key.partition(":")
        if _quote(found) == quote_id and chat == str(chat_id) and key not in kept:
            return int(msg_id)
    return None


async def quote_of(ctx: AppContext, chat_id: int, msg_id: int) -> int | None:
    found = (await ctx.kv.get(STATE) or {}).get(_key(chat_id, msg_id))
    return _quote(found) if found is not None else None


async def _as_chat(ctx: AppContext, msg: IncomingMessage, quote_id: int) -> IncomingMessage:
    """His message as the quote in «бот»: what the chat path records, answers and replies to."""
    return replace(msg, msg_id=quote_id, thread_id=await ctx.bot_thread(), topic="bot", reply_to_msg_id=None)


def _kept_receipts(ctx: AppContext) -> set[tuple[int, int]]:
    return ctx.extras.setdefault("plan_input_kept_receipts", set())


def kept_receipt(ctx: AppContext, chat_id: int, src_msg_id: int) -> None:
    """A receipt of only «☑️ уже в плане» went out under src (services/capture: no captures row for it): when src
    is a quote, what it says is in the plan all the same and his message goes."""
    seen = _kept_receipts(ctx)
    if len(seen) > MAX_KEPT_RECEIPTS:
        seen.clear()  # read right after the chat path: an old mark is never wanted
    seen.add((chat_id, src_msg_id))


async def _recorded(ctx: AppContext, chat_id: int, quote_id: int) -> bool:
    """What the quote says is in the plan: its items (a receipt is out for it),
    or a receipt of lines already there («☑️ уже в плане»)."""
    items = [i for i in await ctx.items.by_source(chat_id, quote_id) if i.is_open]
    if items and all(i.meta.get("fallback") for i in items):
        return False  # kept as is while the model was out is no reading of it: his message stays, 🤔
    if items:
        return True
    if (chat_id, quote_id) in _kept_receipts(ctx):
        _kept_receipts(ctx).discard((chat_id, quote_id))
        return True
    row = await ctx.db.fetchone(
        "SELECT 1 FROM captures WHERE chat_id = ? AND src_msg_id = ? AND state = 'recorded' AND "
        "(item_ids != '[]' OR kept_ids != '[]')", (chat_id, quote_id))
    return row is not None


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
