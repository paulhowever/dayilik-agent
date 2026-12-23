"""Plain text messages and their edits. Media handlers live in the media feature."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from planner.bot.convert import resolve_topic, to_incoming
from planner.bot.handlers_core import short_help
from planner.context import AppContext
from planner.services import capture, capture_edits, chat_actions, hints, reminders
from planner.services.chat import chat_text
from planner.services.dispatch import dispatch_edit, dispatch_text
from planner.topics import CHAT_ROLES

log = logging.getLogger(__name__)

# What the media feature does not read for another person (voice, records, other files)
# is said, not dropped
NO_MEDIA = "Такое пока не разбираю: напиши текстом, запишу. Фото, PDF и xlsx — разбираю."
ALBUM_WAIT = 1.5  # seconds a bare part of an album waits for a captioned one (Telegram brings the rest within a second)
ALBUM_TTL = 60.0  # seconds an album is remembered: a late part of it is still not answered again
ALBUMS = "guest:albums"  # ctx.extras: (chat id, media_group_id) -> _Album
# The last resort for a command nobody answered: another person's private chat, and the owner's
# chats with the bot. His topics it/work/me never reach a handler (bot/usage), so nothing is said there.
UNKNOWN_COMMAND = "Нет такой команды. Что умею — /help."
COMMAND_LIKE = r"^/\w+(@\w+)?(\s|$)"  # «/foo», «/foo@bot bar»; not «/usr/bin», not a lone «/»


async def answers_unknown(message: Message, ctx: AppContext) -> bool:
    """Where the last resort answers: another person's private chat, the owner's «бот», feed and private chat."""
    if not ctx.forum:  # no topics: his private chat is his «бот»
        return message.chat.type == "private"
    return await resolve_topic(ctx, message) in CHAT_ROLES


async def topic_service(message: Message, ctx: AppContext) -> None:
    await resolve_topic(ctx, message)


async def on_text(message: Message, ctx: AppContext, bot: Bot) -> None:
    topic = await resolve_topic(ctx, message)
    if topic in CHAT_ROLES and message.reply_to_message is None and hints.asks_what_i_can(message.text or ""):
        await short_help(message, ctx, bot)  # «что ты умеешь?»: the map of /help, by code
        return
    if topic in CHAT_ROLES:  # the «бот» topic and his private chat: a chat with the model, never plan lines
        quoted = message.reply_to_message.text if message.reply_to_message and message.reply_to_message.text \
            and message.reply_to_message.message_id != message.message_thread_id else None
        await chat_text(ctx, to_incoming(message, topic=topic, tz=ctx.clock.tz), quoted=quoted)
        return
    await dispatch_text(ctx, to_incoming(message, topic=topic, tz=ctx.clock.tz))


@dataclass
class _Album:
    """An album of his while its parts arrive (separate updates sharing a media_group_id)."""

    at: float  # time.monotonic() of the first part seen
    captioned: bool = False  # a part with a caption was answered: the album's one reply
    waiting: bool = False  # a bare part waits for a caption, and says NO_MEDIA if none comes


def _album_of(ctx: AppContext, message: Message) -> _Album | None:
    """The state of the album the message is a part of (None: not a part of one); albums older than ALBUM_TTL go."""
    if not message.media_group_id:
        return None
    albums: dict[tuple[int, str], _Album] = ctx.extras.setdefault(ALBUMS, {})
    now = time.monotonic()
    for key in [k for k, a in albums.items() if now - a.at > ALBUM_TTL]:
        del albums[key]
    return albums.setdefault((message.chat.id, message.media_group_id), _Album(now))


async def on_guest_media(message: Message, ctx: AppContext) -> None:
    """A voice message, photo or file in another person's private chat: its caption is a message like typed text
    (as in «бот»), none — one honest line. An album gets one reply: the receipt of its (first) caption,
    whichever part carries it, or one NO_MEDIA after a bare part waited ALBUM_WAIT for a caption."""
    if ctx.runs_instance or message.chat.type != "private":
        return
    album = _album_of(ctx, message)
    if (message.caption or "").strip():
        if album is not None:
            if album.captioned:
                return
            album.captioned = True
        await chat_text(ctx, to_incoming(message, topic=await resolve_topic(ctx, message), tz=ctx.clock.tz))
        return
    if album is not None:
        if album.captioned or album.waiting:
            return  # the album has its reply, or a part already waits for one
        album.waiting = True
        await asyncio.sleep(ALBUM_WAIT)  # its own task (polling handles updates as tasks): the other parts go on
        if album.captioned:
            return
    await ctx.tg.send(NO_MEDIA, chat_id=message.chat.id, reply_to=message.message_id)


async def on_unknown_command(message: Message) -> None:
    await message.reply(UNKNOWN_COMMAND)


async def on_edit(message: Message, ctx: AppContext) -> None:
    topic = await resolve_topic(ctx, message)
    if topic in CHAT_ROLES:  # only an edit of news already in the plan means something there
        await capture_edits.on_edit(ctx, to_incoming(message, topic=topic, tz=ctx.clock.tz))
        return
    await dispatch_edit(ctx, to_incoming(message, topic=topic, tz=ctx.clock.tz))


async def on_reminder_button(query: CallbackQuery, ctx: AppContext) -> None:
    parts = (query.data or "").split(":")
    message = query.message if isinstance(query.message, Message) else None
    if message is None or len(parts) < 3 or not parts[2].isdigit():
        await query.answer("Устарело")
        return
    rid = int(parts[2])
    if parts[1] == "x":
        what = await reminders.cancel(ctx, rid)
        await query.answer("Отменил" if what else "Уже не актуально")
        if what:
            await ctx.tg.edit(message.message_id, f"<s>⏰ {escape(what)}</s> — отменено", chat_id=message.chat.id)
        return
    if parts[1] == "s" and len(parts) > 3 and parts[3].isdigit():
        due = await reminders.snooze(ctx, rid, int(parts[3]))
        if due is None:
            await query.answer("Устарело")
            return
        when = reminders.when_text(ctx, due)
        await query.answer(f"Напомню {when}")
        await ctx.tg.edit(message.message_id, f"{message.html_text} — отложено на {when}", chat_id=message.chat.id)
        return
    await query.answer()


async def on_offer_button(query: CallbackQuery, ctx: AppContext) -> None:
    """A next-step button under a receipt (services/hints): «⏰ Напомнить за день» / «⏰ За 30 мин» sets the
    reminder he asked for by the press, says when with «Отменить», and leaves the receipt's other buttons."""
    parts = (query.data or "").split(":")
    message = query.message if isinstance(query.message, Message) else None
    if message is None or len(parts) != 3 or not parts[1].isdigit() or parts[2] not in hints.OFFER_KEYS:
        await query.answer("Устарело")
        return
    item = await ctx.items.get(int(parts[1]))
    due = hints.offer_due(ctx, parts[2], item) if item is not None and item.is_open else None
    if item is None or due is None:
        await query.answer("Устарело")
        return
    async with ctx.db.transaction():  # a double tap sets one reminder
        if await hints.pending_for(ctx, int(parts[1])):
            rid = None
        else:
            rid = await reminders.add(ctx, item.title, due, chat_id=message.chat.id,
                                      thread_id=message.message_thread_id, item_id=int(parts[1]))
    if rid is None:
        await query.answer("Уже напомню")
        return
    await hints.pressed(ctx, hints.OFFER_KEYS[parts[2]])
    when = reminders.when_text(ctx, due)
    await query.answer(f"Напомню {when}")
    rows = message.reply_markup.inline_keyboard if message.reply_markup else []
    rest = [r for r in ([b for b in row if b.callback_data != query.data] for row in rows) if r]
    try:  # a receipt too old or deleted keeps its button; the reminder is set, so the word below still goes
        await ctx.tg.edit(message.message_id, message.html_text, chat_id=message.chat.id,
                          kb=InlineKeyboardMarkup(inline_keyboard=rest) if rest else None)
    except (LookupError, TelegramAPIError) as exc:
        log.warning("offer press: the receipt %s was not edited (%s)", message.message_id, type(exc).__name__)
    await ctx.tg.send(f"⏰ Напомню {when} — {escape(item.title)}", thread_id=message.message_thread_id,
                      reply_to=message.message_id, chat_id=message.chat.id,
                      kb=reminders._kb_cancel(rid))  # the same «Отменить» as a typed «напомни»


async def on_history_offer(query: CallbackQuery, ctx: AppContext) -> None:
    """«🔎 Искать в истории» under an answer (services/hints): the question it answered, asked again as
    /q asks it (the history tool); a press by someone else or with the tools or hints off is «Устарело»."""
    message = query.message if isinstance(query.message, Message) else None
    asked = message.reply_to_message if message is not None else None
    question = (asked.text or "").strip() if asked is not None else ""
    if (message is None or not question or not ctx.runs_instance or not ctx.owner.is_owner(query.from_user.id)
            or not await ctx.kv.get("hints") or not await ctx.kv.get("history_tools")):
        await query.answer("Устарело")
        return
    await hints.pressed(ctx, hints.HISTORY_KEY)
    await query.answer()
    from planner.services import assistant

    await ctx.metrics.note("assistant", "question")
    await assistant.reply(ctx, question, chat_id=message.chat.id, thread_id=message.message_thread_id,
                          reply_to=message.message_id, ask_history=True)


async def on_chat_action(query: CallbackQuery, ctx: AppContext) -> None:
    """«Да / Нет» under a chat answer that proposed an action (hide classes, remember, a setting)."""
    parts = (query.data or "").split(":")
    message = query.message if isinstance(query.message, Message) else None
    if message is None or len(parts) != 3 or not parts[1].isdigit():
        await query.answer("Устарело")
        return
    rows = message.reply_markup.inline_keyboard if message.reply_markup else []
    # a move button under a receipt: its «Не то» and the other moves stay
    rest = [r for r in ([b for b in row if not (b.callback_data or "").startswith(f"ia:{parts[1]}:")] for row in rows)
            if r]
    if parts[2] == "ask":  # a hint's «Следить»: the question and «Да / Нет» in its place, nothing changes yet
        question = await chat_actions.asked(ctx, int(parts[1]))
        await query.answer(None if question is not None else "Устарело")
        if question is not None:
            await ctx.tg.edit(message.message_id, f"{message.html_text}\n{question}", chat_id=message.chat.id,
                              kb=InlineKeyboardMarkup(inline_keyboard=[*rest, chat_actions.yes_no(int(parts[1]))]))
        return
    await query.answer()  # first: resolve syncs the calendar, and Telegram drops a callback answered late
    result = await chat_actions.resolve(ctx, int(parts[1]), parts[2] == "y")
    await ctx.tg.edit(message.message_id, f"{message.html_text}\n{result}", chat_id=message.chat.id,
                      kb=InlineKeyboardMarkup(inline_keyboard=rest) if rest else None)


async def on_capture_button(query: CallbackQuery, ctx: AppContext) -> None:
    """«📌 В план» under an answer that looked like news, «Не то», «какой предмет?» and «→ группе» under a receipt
    (services/capture).
    «В план» parses the lines (a model call): the press is answered first, or Telegram's callback times out and
    the spinner hangs; the edited message then shows the result."""
    parts = (query.data or "").split(":", 2)  # «sh:<circle>» is one action
    message = query.message if isinstance(query.message, Message) else None
    if message is None or len(parts) != 3 or not parts[1].isdigit():
        await query.answer("Устарело")
        return
    capture_id, action = int(parts[1]), parts[2]
    toast = await capture.blocked(ctx, capture_id, action, msg_id=message.message_id)
    if toast is not None:
        await query.answer(toast)
        return
    if action not in ("add", "undo"):  # no model, quick: the toast says what came of the tap
        await query.answer(await capture.press(ctx, capture_id, action, chat_id=message.chat.id,
                                               msg_id=message.message_id, html=message.html_text,
                                               kb=message.reply_markup))
        return
    # Answer before the slow work (a model parse, CalDAV): Telegram rejects a late answer, and the error would
    # come after the items were written. A tap that lost a race in press() changes nothing (press edits nothing).
    await query.answer("Записываю…" if action == "add" else None)
    await capture.press(ctx, capture_id, action, chat_id=message.chat.id, msg_id=message.message_id,
                        html=message.html_text)


async def on_gone_button(query: CallbackQuery) -> None:
    """«Снять / Оставить» of the removed weekly «висят без даты»: an old list may
    still be in the feed, and an unanswered button would spin."""
    await query.answer("Кнопка устарела")


def build_router() -> Router:
    """Plain text, edits and the reminder/assistant buttons; last in the dispatcher.
    A fresh router per call: an aiogram router can be attached to one dispatcher only."""
    router = Router(name="core-messages")
    router.message.register(topic_service, F.forum_topic_created | F.forum_topic_edited)
    router.message.register(on_text, F.text & ~F.text.startswith("/"))
    router.message.register(on_guest_media, F.voice | F.video_note | F.audio | F.video | F.photo | F.document)
    # after every router of the dispatcher: a command a core or feature handler answers never gets here
    router.message.register(on_unknown_command, F.text.regexp(COMMAND_LIKE), answers_unknown)
    router.edited_message.register(on_edit, F.text)
    router.callback_query.register(on_reminder_button, F.data.startswith("rm:"))
    router.callback_query.register(on_chat_action, F.data.startswith("ia:"))
    router.callback_query.register(on_offer_button, F.data.startswith("of:"))
    router.callback_query.register(on_history_offer, F.data == f"{hints.COMMAND}q")
    router.callback_query.register(on_capture_button, F.data.startswith("cap:"))
    router.callback_query.register(on_gone_button, F.data.startswith("ud:"))
    return router
