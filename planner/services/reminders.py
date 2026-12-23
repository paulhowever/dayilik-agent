"""«напомни в 18 позвонить» in the «бот» topic: the only alarms the bot sets, and only when asked.

The model reads the time from free text (it knows today's date); the bot stores the reminder, confirms in one
line with a «Отменить» button and, when the time comes, sends one message with +15 мин / +1 ч / Завтра.
Requested reminders are not proactive messages: no daily limit, no quiet hours.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from html import escape
from typing import TYPE_CHECKING, Any

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.llm.base import BudgetExceeded, LLMError
from planner.services import assistant, capture
from planner.text import remind
from planner.text.dates import WEEKDAY_UPPER, fmt_day

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import IncomingMessage

log = logging.getLogger(__name__)

REMIND_RE = re.compile(r"^\s*(напомни|напомнить|поставь напоминание|напоминание)(?![а-яё])", re.IGNORECASE)
# The request said after the time («завтра в 9 напомни полить цветы»): the imperative only — «напомнить Коле»
# and «отправить напоминание» inside a line are his deeds, not a request to the bot
REMIND_ANYWHERE_RE = re.compile(r"(?<![а-яё])(?:напомни|поставь\s+напоминание)(?![а-яё])", re.IGNORECASE)
SNOOZES = (("+15 мин", 15), ("+1 ч", 60), ("Завтра", 24 * 60))
MAX_AHEAD = timedelta(days=366)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "is_reminder": {"type": "boolean"},
        "when": {"type": "string"},
        "text": {"type": "string"},
    },
    "required": ["is_reminder", "when", "text"],
    "additionalProperties": False,
}
SYSTEM = """Ты разбираешь просьбу поставить напоминание в Telegram-боте. Верни JSON:
- is_reminder: true, если человек просит напомнить ему о чём-то в будущем; false, если это вопрос \
(«напомни, что у меня завтра?», «напомни, как зовут…») — на такое отвечает другой ассистент;
- when: дата и время напоминания по Москве в формате YYYY-MM-DD HH:MM; «в 18» — 18:00 сегодня, а если это \
время уже прошло — завтра; «утром» — 09:00, «днём» — 13:00, «вечером» — 19:00; «через 2 часа» — от текущего \
времени; если время не сказано, но есть день — 10:00 этого дня; если непонятно когда — пустая строка;
- text: что напомнить, коротко, словами человека, без «напомни» и без времени («позвонить маме»)."""


# The receipt of a guest's «напомни …» kept as is: the time was not read (the model is out, the code found none)
NO_TIME = "Время не разобрал — {why}; записал как есть"


def wants_reminder(text: str) -> bool:
    return bool(REMIND_RE.match(text or "") or REMIND_ANYWHERE_RE.search(text or ""))


def _kb_cancel(rid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Отменить", callback_data=f"rm:x:{rid}")]])


def _kb_snooze(rid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=label, callback_data=f"rm:s:{rid}:{minutes}") for label, minutes in SNOOZES]])


def when_text(ctx: AppContext, due: datetime) -> str:
    local = ctx.clock.local(due)
    return f"{fmt_day(local.date(), ctx.clock.today())} {local:%H:%M}"


async def _parse(ctx: AppContext, text: str) -> tuple[bool, datetime | None, str]:
    now = ctx.clock.now()
    content = (f"Сейчас {WEEKDAY_UPPER[now.weekday()].lower()}, {now:%Y-%m-%d %H:%M} по Москве.\n"
               f"Сообщение: {text}")
    data = await ctx.llm.complete("reminder", SCHEMA, "text", system=SYSTEM, content=content, max_tokens=200)
    if not isinstance(data, dict):
        return True, None, ""
    what = " ".join(str(data.get("text") or "").split())[:300]
    if not data.get("is_reminder"):
        return False, None, what
    try:
        due = datetime.strptime(str(data.get("when") or "").strip(), "%Y-%m-%d %H:%M").replace(tzinfo=ctx.clock.tz)
    except ValueError:
        return True, None, what
    if not now - timedelta(minutes=1) <= due <= now + MAX_AHEAD:
        return True, None, what
    return True, due, what


async def handle(ctx: AppContext, text: str, *, chat_id: int, thread_id: int | None, reply_to: int | None,
                 msg: IncomingMessage | None = None) -> bool:
    """True when the message was a reminder request (answered here); False lets the chat model answer it. msg: the
    message itself, so another person's request is not lost when the model cannot read it (_without_model)."""
    try:
        is_reminder, due, what = await _parse(ctx, text)
    except BudgetExceeded as exc:
        if msg is not None:  # his too: a time said outright is read by code
            return await _without_model(ctx, text, msg, exc)
        await ctx.tg.send("на сегодня лимит запросов к модели всё, напоминание не поставил", thread_id=thread_id,
                          reply_to=reply_to, chat_id=chat_id)
        return True
    except LLMError as exc:
        if msg is not None:
            return await _without_model(ctx, text, msg, exc)
        log.warning("reminder parse failed: %s", exc)
        is_reminder, due, what = True, None, ""
    if not is_reminder:
        return False
    if due is None or not what:
        await ctx.tg.send("не понял, когда напомнить. Напиши, например: «напомни завтра в 10 оплатить интернет»",
                          thread_id=thread_id, reply_to=reply_to, chat_id=chat_id)
        return True
    rid = await add(ctx, what, due, chat_id=chat_id, thread_id=thread_id)
    await ctx.tg.send(f"⏰ ок, {when_text(ctx, due)} — {escape(what)}", thread_id=thread_id, reply_to=reply_to,
                      chat_id=chat_id, kb=_kb_cancel(rid))
    return True


async def _without_model(ctx: AppContext, text: str, msg: IncomingMessage, exc: LLMError) -> bool:
    """A «напомни …» (his or another person's) while the model cannot read it (the limit, the provider down): a
    time said outright is read by code and the reminder set as usual; otherwise the whole message is kept as is, with a
    receipt that says the time was not read (a question is not kept: it is said when to ask again)."""
    log.warning("reminder parse failed, read by code: %s", exc)
    where = {"thread_id": msg.thread_id, "reply_to": msg.msg_id, "chat_id": msg.chat_id}
    got = remind.read(text, ctx.clock.local(ctx.clock.now()))
    if got is not None:
        rid = await add(ctx, got.what, got.due, chat_id=msg.chat_id, thread_id=msg.thread_id)
        await ctx.tg.send(f"⏰ ок, {when_text(ctx, got.due)} — {escape(got.what)}", kb=_kb_cancel(rid), **where)
        return True
    down = assistant.down_of(ctx, exc)
    if text.rstrip().endswith("?") or not await capture.enabled(ctx):
        await ctx.tg.send(down, **where)
        return True
    await assistant.keep_as_is(ctx, msg, down, head=NO_TIME.format(why=down.why[0].lower() + down.why[1:]))
    return True


async def add(ctx: AppContext, text: str, due: datetime, *, chat_id: int, thread_id: int | None,
              item_id: int | None = None) -> int:
    return await ctx.db.execute(
        "INSERT INTO reminders (chat_id, thread_id, text, due_at, created_at, item_id) VALUES (?, ?, ?, ?, ?, ?)",
        (chat_id, thread_id, text, due.isoformat(), ctx.clock.now().isoformat(), item_id),
    )


async def send_due(ctx: AppContext) -> int:
    """Every minute: send what is due, oldest first. A failed send stays for the next minute."""
    rows = await ctx.db.fetchall("SELECT * FROM reminders WHERE sent = 0 ORDER BY due_at, id")
    now = ctx.clock.now()
    sent = 0
    for row in rows:
        if datetime.fromisoformat(row["due_at"]) > now:
            continue
        try:
            await ctx.tg.send(f"⏰ {escape(row['text'])}", thread_id=row["thread_id"], chat_id=row["chat_id"],
                              kb=_kb_snooze(row["id"]))
        except (TelegramBadRequest, TelegramForbiddenError) as exc:  # the topic is gone: once into «бот», then never
            log.warning("reminder %s rejected: %s", row["id"], type(exc).__name__)
            await ctx.db.execute("UPDATE reminders SET sent = -1 WHERE id = ?", (row["id"],))
            bot_thread = await ctx.bot_thread()
            if ctx.owner.in_planner(row["chat_id"]) and bot_thread not in (None, row["thread_id"]):
                try:
                    await ctx.tg.send(f"⏰ {escape(row['text'])}", thread_id=bot_thread, chat_id=row["chat_id"])
                except Exception as again:  # noqa: BLE001 - said once at most
                    log.warning("reminder %s not sent to the bot topic: %s", row["id"], type(again).__name__)
            continue
        except Exception as exc:  # noqa: BLE001 - Telegram hiccup: try again next minute
            log.warning("reminder %s not sent: %s", row["id"], type(exc).__name__)
            continue
        await ctx.db.execute("UPDATE reminders SET sent = 1 WHERE id = ?", (row["id"],))
        sent += 1
    return sent


async def snooze(ctx: AppContext, rid: int, minutes: int) -> datetime | None:
    """Only a reminder that rang (sent = 1) moves, read and written in one transaction: a second press of the same
    button (a double tap, a repeated callback) finds it waiting again and returns None instead of adding a day."""
    async with ctx.db.transaction():
        row = await ctx.db.fetchone("SELECT * FROM reminders WHERE id = ? AND sent = 1", (rid,))
        if row is None:
            return None
        now = ctx.clock.now()
        if minutes >= 24 * 60:  # «Завтра»: the same time of day as asked, the next day still ahead
            due = datetime.fromisoformat(row["due_at"]) + timedelta(days=1)
            while due <= now:
                due += timedelta(days=1)
        else:
            due = now + timedelta(minutes=minutes)
        await ctx.db.execute("UPDATE reminders SET due_at = ?, sent = 0 WHERE id = ?", (due.isoformat(), rid))
    return due


async def cancel(ctx: AppContext, rid: int) -> str | None:
    row = await ctx.db.fetchone("SELECT text FROM reminders WHERE id = ? AND sent = 0", (rid,))
    if row is None:
        return None
    await ctx.db.execute("DELETE FROM reminders WHERE id = ?", (rid,))
    return str(row["text"])


async def upcoming(ctx: AppContext) -> list[tuple[int, datetime, str]]:
    rows = await ctx.db.fetchall("SELECT id, due_at, text FROM reminders WHERE sent = 0 ORDER BY due_at, id")
    return [(r["id"], datetime.fromisoformat(r["due_at"]), r["text"]) for r in rows]
