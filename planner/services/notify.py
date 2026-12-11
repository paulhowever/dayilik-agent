"""Proactive messages: daily limit, quiet hours (deferred to an outbox, like what Telegram refused with a 429) and
per-topic mutes.

Direct replies to the user's own commands don't go through here and don't count toward the limit.
The morning plan and the evening check are the backbone of the day: the limit never cuts them (they still count).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup

from planner.clock import Clock
from planner.db import Database
from planner.repo.settings import KVSettings
from planner.repo.small import MutesRepo
from planner.repo.topics import TopicsRepo
from planner.text.schedule import hhmm
from planner.tg import Messenger, send_silently

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

ESSENTIAL = frozenset({"morning", "evening"})
# Why nothing went out now, but the outbox holds it (the callers count it as said, the deadlines leave out what a held
# morning lists): the quiet hours, or Telegram's 429 on both attempts (planner/tg.paced). One word for both.
QUEUED = "quiet_hours"
# A person's own group refusing a send: a topic he deleted (Bot API: «message thread not found»;
# TOPIC_DELETED, TOPIC_ID_INVALID kept for other servers' words), and the bot's rights there taken away.
TOPIC_GONE = ("thread not found", "topic_deleted", "topic_id_invalid")
NO_RIGHTS = ("not enough rights", "chat_write_forbidden", "have no rights", "need administrator rights")
Trouble = Callable[[str, str | None], Awaitable[object]]  # («topic», the role of the topic gone) or («rights», None)


def in_quiet_hours(now: datetime, spec: str) -> bool:
    """spec like '23:30-08:00'; windows may wrap midnight."""
    start_s, end_s = spec.split("-")
    start, end = hhmm(start_s), hhmm(end_s)
    t = now.timetz().replace(tzinfo=None)
    if start <= end:
        return start <= t < end
    return t >= start or t < end


class Notifier:
    def __init__(
        self, *, tg: Messenger, kv: KVSettings, mutes: MutesRepo, topics: TopicsRepo, db: Database, clock: Clock
    ) -> None:
        self.tg = tg
        self.kv = kv
        self.mutes = mutes
        self.topics = topics
        self.db = db
        self.clock = clock
        # A person whose planner lives in his own group: his private chat, where a summary the group refuses goes;
        # trouble tells him why, once. None for the owner and for a person in his private chat.
        self.away: int | None = None
        self.trouble: Trouble | None = None

    async def sent_today(self) -> int:
        day = self.clock.today().isoformat()
        sql = "SELECT COUNT(*) FROM proactive_log WHERE day = ? AND sent = 1 AND kind NOT LIKE 'ping:%'"
        return int(await self.db.fetchval(sql, (day,)) or 0)

    async def _log(self, kind: str, sent: bool, reason: str | None = None) -> None:
        now = self.clock.now()
        await self.db.execute(
            "INSERT INTO proactive_log (ts, day, kind, sent, reason) VALUES (?, ?, ?, ?, ?)",
            (now.isoformat(), now.date().isoformat(), kind, int(sent), reason),
        )

    async def send(
        self,
        kind: str,
        text: str,
        *,
        topic: str = "summary",
        kb: InlineKeyboardMarkup | None = None,
        mute_topic: str | None = None,
        defer: bool = True,
    ) -> int | None:
        """Send a proactive message. Returns the message id, or None when muted, deferred or over the limit.

        Messages that land in quiet hours go to the outbox (unless defer=False, then they are dropped); so do those
        Telegram refused with a 429 twice (with defer=False the 429 is raised, the caller keeps its copy).
        """
        msg_id, _ = await self.send_why(kind, text, topic=topic, kb=kb, mute_topic=mute_topic, defer=defer)
        return msg_id

    async def send_why(
        self,
        kind: str,
        text: str,
        *,
        topic: str = "summary",
        kb: InlineKeyboardMarkup | None = None,
        mute_topic: str | None = None,
        defer: bool = True,
    ) -> tuple[int | None, str | None]:
        """send, with why nothing went out now: QUEUED (in the outbox when defer), "muted",
        "daily_limit"; None when sent."""
        return await self._deliver(kind, text, topic=topic, kb=kb, mute_topic=mute_topic, defer=defer)

    async def send_photo(
        self, kind: str, photo: bytes, caption: str = "", *, topic: str = "summary", mute_topic: str | None = None,
    ) -> int | None:
        """A proactive picture under the same rules as send. The outbox keeps text only, so a picture that lands
        in quiet hours is dropped (with a log row) instead of deferred."""
        if await self._blocked(kind, mute_topic):
            return None
        msg_id = await self.tg.send_photo(photo, caption=caption, thread_id=await self._thread(topic))
        await self._log(kind, True)
        return msg_id

    async def send_silent(self, kind: str, text: str, *, topic: str = "bot") -> int | None:
        """A line he reads when he looks: no sound, never in the quiet hours nor past a 429 (None then, nothing queued:
        the caller keeps its copy and tries again), not cut by the daily limit (one line a day). Logged like the
        rest."""
        if in_quiet_hours(self.clock.now(), await self.kv.get("quiet_hours")):
            return None
        try:
            msg_id = await send_silently(self.tg, text, thread_id=await self._thread(topic))
        except TelegramRetryAfter as exc:
            log.warning("silent %s not sent: 429, %s s", kind, exc.retry_after)
            return None
        await self._log(kind, True)
        return msg_id

    async def _thread(self, topic: str) -> int | None:
        """topic «feed»: the bot's feed, or its chat topic while no feed is bound. A plan topic (summary) is
        redirected there on the HTTP layer anyway (QuietTopics)."""
        if topic == "feed":
            return await self.topics.feed_thread(await self.kv.get("bot_topic"))
        if topic == "bot":  # the «бот» chat: the setting bot_topic, like ctx.bot_thread()
            return await self.topics.bot_thread(await self.kv.get("bot_topic"))
        return await self.topics.thread_for(topic)

    async def _limit(self) -> int:
        return int(await self.kv.get("push_limit"))

    async def _blocked(
        self, kind: str, mute_topic: str | None, on_quiet: Callable[[datetime], Awaitable[None]] | None = None
    ) -> str | None:
        """Why the message may not go out now (logged), or None. on_quiet runs before a quiet-hours refusal."""
        now = self.clock.now()
        reason = None
        if mute_topic and await self.mutes.is_muted(mute_topic, now):
            reason = "muted"
        elif in_quiet_hours(now, await self.kv.get("quiet_hours")):
            reason = QUEUED
            if on_quiet is not None:
                await on_quiet(now)
        elif kind not in ESSENTIAL and await self.sent_today() >= await self._limit():
            reason = "daily_limit"
            log.info("proactive %s skipped: daily limit", kind)
        if reason:
            await self._log(kind, False, reason)
        return reason

    async def _deliver(
        self, kind: str, text: str, *, topic: str, kb: InlineKeyboardMarkup | None, mute_topic: str | None,
        defer: bool,
    ) -> tuple[int | None, str | None]:
        async def to_outbox(now: datetime) -> None:
            await self.db.execute(
                "INSERT INTO outbox (created_at, kind, topic, text, kb, mute_topic) VALUES (?, ?, ?, ?, ?, ?)",
                (now.isoformat(), kind, topic, text, kb.model_dump_json() if kb else None, mute_topic),
            )

        reason = await self._blocked(kind, mute_topic, to_outbox if defer else None)
        if reason:
            return None, reason
        try:
            msg_id = await self._send(text, topic, kb)
        except TelegramRetryAfter as exc:  # refused for certain, so the queued copy is the only one
            if not defer:
                raise
            log.warning("proactive %s queued: 429, %s s", kind, exc.retry_after)
            await to_outbox(self.clock.now())
            await self._log(kind, False, QUEUED)
            return None, QUEUED
        await self._log(kind, True)
        return msg_id, None

    async def _send(self, text: str, topic: str, kb: InlineKeyboardMarkup | None) -> int:
        """To the topic's thread; in a person's own group a deleted topic is forgotten and the next place tried (the
        feed falls back to «Бот», «Бот» to General), and a group that refuses the bot goes to his private chat."""
        for _ in range(4):  # every round forgets one topic: a few at most
            thread_id = await self._thread(topic)
            try:
                return await self.tg.send(text, thread_id=thread_id, kb=kb)
            except (TelegramBadRequest, TelegramForbiddenError) as exc:
                if self.away is None:
                    raise
                reason = str(exc).lower()
                # the thread the request really went to: QuietTopics moves a plan topic's send to the feed in place
                gone = getattr(getattr(exc, "method", None), "message_thread_id", None) or thread_id
                if gone is not None and isinstance(exc, TelegramBadRequest) and any(w in reason for w in TOPIC_GONE):
                    role = await self.topics.role_for(gone)
                    await self.topics.forget([gone])
                    log.warning("a topic of his group is gone (%s): forgotten", role)
                    await self._tell("topic", role)
                    continue
                if isinstance(exc, TelegramBadRequest) and not any(w in reason for w in NO_RIGHTS):
                    raise
                log.warning("his group refused the bot (%s): to his private chat", type(exc).__name__)
                await self._tell("rights", None)
                return await self.tg.send(text, chat_id=self.away, kb=kb)
        return await self.tg.send(text, chat_id=self.away, kb=kb)

    async def _tell(self, kind: str, role: str | None) -> None:
        if self.trouble is None:
            return
        try:
            await self.trouble(kind, role)
        except Exception:  # the line about it is a bonus: the summary itself must still go
            log.warning("the trouble line was not sent", exc_info=True)

    async def flush_outbox(self) -> int:
        """Send messages that waited out the quiet hours or a 429, oldest first.

        A row is removed only once it is sent (or its topic is muted); over the daily limit the ordinary ones
        stay queued for the next day (morning and evening still go), and a network error keeps it for the next
        flush. A row Telegram rejects (topic deleted, bad markup) or one that cannot be decoded is dropped: it
        must not block the rest.
        """
        if in_quiet_hours(self.clock.now(), await self.kv.get("quiet_hours")):
            return 0
        rows = await self.db.fetchall("SELECT * FROM outbox ORDER BY id")
        sent = 0
        for row in rows:
            if row["kind"] not in ESSENTIAL and await self.sent_today() >= await self._limit():
                continue  # stays queued; a morning or evening behind it still goes (the limit never cuts them)
            try:
                kb = InlineKeyboardMarkup.model_validate_json(row["kb"]) if row["kb"] else None
                msg_id, reason = await self._deliver(
                    row["kind"], row["text"], topic=row["topic"], kb=kb, mute_topic=row["mute_topic"], defer=False
                )
            except (TelegramBadRequest, TelegramForbiddenError, ValueError) as exc:
                log.warning("outbox row %s dropped: %s", row["id"], type(exc).__name__)
                await self.db.execute("DELETE FROM outbox WHERE id = ?", (row["id"],))
                continue
            except Exception as exc:  # noqa: BLE001 - network trouble: keep the row for the next flush
                log.warning("outbox send failed: %s", type(exc).__name__)
                break
            if reason in ("daily_limit", QUEUED):
                break
            await self.db.execute("DELETE FROM outbox WHERE id = ?", (row["id"],))
            sent += 1 if msg_id else 0
        return sent


async def ping_owner(ctx: AppContext, text: str, *, who: str,
                     then: Callable[[int | None, int | None], Awaitable[object]] | None = None,
                     kb: InlineKeyboardMarkup | None = None) -> int | None:
    """A ping he asked for: to his private chat with the bot; the «бот» topic only if Telegram refuses the DM (he
    never pressed Start there). `then(chat_id, thread_id)` runs right after the text where it went (a sticker);
    when it fails after the DM, the text goes to the «бот» topic as well. `kb`: the text's buttons, wherever it
    goes. Returns the id of the message sent."""
    owner = ctx.owner.dm_chat
    if owner:
        try:
            msg_id = await ctx.tg.send(text, chat_id=owner, kb=kb)
            await ctx.notifier._log(f"ping:{who}", True, "dm")
            if then is not None:
                await then(owner, None)
            return msg_id
        except Exception as exc:  # noqa: BLE001 - e.g. Forbidden: bot can't initiate conversation
            log.warning("%s: DM failed (%s), using the bot topic", who, type(exc).__name__)
    thread = await ctx.bot_thread()
    msg_id = await ctx.tg.send(text, thread_id=thread, kb=kb)
    await ctx.notifier._log(f"ping:{who}", True, "bot")
    if then is not None:
        await then(None, thread)
    return msg_id
