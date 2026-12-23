"""Message -> segments -> drafts -> items + cards. Edits are applied line by line, without duplicates."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import TYPE_CHECKING

from planner.services import rights
from planner.services.bus import ItemEvent, LinesClosed
from planner.models import STAGE_LABELS, IncomingMessage, Item, ItemStatus, ItemType, PlanEventKind
from planner.services.dedupe import find_twin, fuller
from planner.services.parse import Draft
from planner.text import importance
from planner.text.diff import diff_segments
from planner.text.glossary import is_glossary_message, parse_glossary
from planner.text.segment import Segment, segment_message
from planner.text.similar import same_title
from planner.topics import IGNORED_ROLES, NO_LLM_ROLES, NOTE_ROLES, reads

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.features.base import Feature
    from planner.services.actions import Group

log = logging.getLogger(__name__)

REWRITE = 6  # more lines than this deleted at once: a rewritten plan
_EXPLICIT_DATE_RE = re.compile(
    r"\d{1,2}[./]\d{1,2}|(?<![а-яё])(?:пн|вт|ср|чт|пт|сб|вс|сегодня|завтра|послезавтра)(?![а-яё])", re.I)
_YEAR_RE = re.compile(r"\b20\d\d\b|\d{1,2}[./]\d{1,2}[./]\d{2,4}")
_STAGE_WORDS = tuple(w.lower() for w in STAGE_LABELS.values())
DONE_AHEAD = timedelta(days=3)  # a deleted line due within this is taken as done

BUDGET_NOTICE = (
    "Дневной лимит вызовов LLM исчерпан, до завтра работаю в режиме «только календарь»: "
    "строки сохраняю как есть, без разбора дат. Разберу их заново, когда поправишь сообщение завтра."
)
POOLS_NOTICE = (
    "⚠️ У GigaChat кончились токены во всех пулах (402 на каждой модели). Строки сохраняю как есть, без разбора "
    "дат; разберу заново, когда поправишь сообщение после пополнения. Расход — /status."
)
ANTHROPIC_NOTICE = (  # the same on LLM_ORDER=anthropic: his balance there is what ran out
    "⚠️ На счёте Anthropic кончились деньги. Строки сохраняю как есть, без разбора дат; разберу заново, когда "
    "поправишь сообщение после пополнения в консоли. Расход — /status."
)
_MAX_LOCKS = 500


@dataclass
class Recorded:
    """What one message did to the plan: the items it created, the open items its lines matched (kept as they
    are) and the journal group to undo it with (None when nothing was written). consumed: a feature or the
    glossary took the message (a vacancy card, a wishlist link): it answered itself. skipped: the lines the parse
    found no deed in."""

    created: list[Item] = field(default_factory=list)
    kept: list[Item] = field(default_factory=list)
    group_id: str | None = None
    fallback: str | None = None
    consumed: bool = False
    skipped: list[str] = field(default_factory=list)


class Intake:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self._locks: dict[tuple[int, int], asyncio.Lock] = {}

    def _lock(self, msg: IncomingMessage) -> asyncio.Lock:
        """aiogram handles updates as concurrent tasks: a message and its quick edits must not interleave."""
        if len(self._locks) > _MAX_LOCKS:
            self._locks = {k: v for k, v in self._locks.items() if v.locked()}
        return self._locks.setdefault((msg.chat_id, msg.msg_id), asyncio.Lock())

    # --- entry points ---------------------------------------------------------

    async def handle_message(self, msg: IncomingMessage) -> list[Item]:
        if not reads(msg.topic):  # it, work, me, gym, fam, General, an unknown topic
            return []
        async with self._lock(msg):
            return await self._new(msg)

    async def capture(self, msg: IncomingMessage, *, quiet: bool = False,
                      twins_in: Callable[[Item], bool] | None = None) -> Recorded:
        """Lines the owner sent to the chat with the bot, recorded as a message in their plan topic (msg.topic)
        under the chat message's own id. A line that matches an open item is that item: it stays where it is.
        quiet: a groupmate's message: no cards and no reaction on it, only the lines the
        model dated are written, and as active items (the owner's receipt with «Не то» is their approval).
        twins_in: a line matches only an item it takes (the answer is read by others than the owner)."""
        async with self._lock(msg):
            return await self._sync(msg, new_message=True, keep_twins=True, quiet=quiet, chat=True,
                                    twins_in=twins_in)

    async def track_external(self, msg: IncomingMessage, drafts: list[Draft], fallback: str | None = None) -> Recorded:
        """Items read from a file (photo, PDF) of msg: one group, tracked at once, a draft with an open
        twin is not saved and never pulls the twin onto the file. The reaction as for a typed line."""
        created: list[Item] = []
        kept: list[Item] = []
        async with self.ctx.actions.group("create", actor="bot") as g:
            for d in drafts:
                item, made = await self._create_or_adopt(g, d.item, "create", keep_twins=True)
                (created if made else kept).append(item)
        await self.show_cards(msg, created, fallback=fallback, tracked=created + kept)
        return Recorded(created, kept, g.id if g.changes else None, fallback)

    async def recapture(self, msg: IncomingMessage) -> Recorded:
        """An edit of a chat message recorded by capture(): its new lines against the old ones. A changed line
        updates its item; a line gone was taken back, not done (in a pinned message a deleted line is done)."""
        async with self._lock(msg):
            return await self._sync(msg, new_message=False, keep_twins=True, retract=True, chat=True)

    async def handle_edit(self, msg: IncomingMessage) -> None:
        if not reads(msg.topic):
            return
        async with self._lock(msg):
            if await self.ctx.messages.get(msg.chat_id, msg.msg_id) is None:
                await self._new(msg)
            else:
                await self._edit(msg)

    async def forgotten(self, msg: IncomingMessage) -> bool:
        """Another person's message whose line snapshot is gone (housekeeping, 30 days) while its items are here:
        read again, each of its lines would be a new item beside them."""
        return (rights.is_person(self.ctx) and not await self.ctx.messages.segments(msg.chat_id, msg.msg_id)
                and bool(await self.ctx.items.by_source(msg.chat_id, msg.msg_id)))

    # --- one pipeline for a new message and an edit ----------------------------------------------

    async def _new(self, msg: IncomingMessage) -> list[Item]:
        return (await self._sync(msg, new_message=True)).created

    async def _edit(self, msg: IncomingMessage) -> None:
        await self._sync(msg, new_message=False)

    async def _sync(self, msg: IncomingMessage, *, new_message: bool, keep_twins: bool = False,
                    retract: bool = False, quiet: bool = False, chat: bool = False,
                    twins_in: Callable[[Item], bool] | None = None) -> Recorded:
        """The message against its stored snapshot (none for a new one: every line is added). Returns what this
        call recorded. keep_twins: an added line matching an open item leaves that item in its own message.
        retract: a removed line drops its items (the chat: «не то»), never closes them as done.
        chat: news from the chat with the bot filed in msg.topic (capture reads «бот», not the topic).
        twins_in: an added line matches only an item it takes."""
        if msg.topic in IGNORED_ROLES or (not new_message and await self.forgotten(msg)):
            return Recorded()
        msg, consumed = await self._store_and_consume(msg, chat=chat)
        if consumed:
            return Recorded(consumed=True)
        old = [] if new_message else await self.ctx.messages.segments(msg.chat_id, msg.msg_id)
        new = self._segment(msg)
        diff = diff_segments(old, new)
        today = self.ctx.clock.today().isoformat()
        retry = [(o, n) for o, n in diff.unchanged if await self._kept_as_is(msg, o, today)]
        if diff.is_empty and not retry:
            await self.ctx.messages.replace_segments(msg.chat_id, msg.msg_id, new)
            return Recorded()

        # LLM call happens before the DB transaction: parse changed and added lines in one request.
        # Lines saved as is without the LLM (meta.fallback) are parsed again, at most once a day.
        to_parse = [n for _, n in diff.changed + retry] + diff.added
        drafts_by_seg: dict[int, list[Draft]] = {}
        fallback: str | None = None
        skipped: list[str] = []
        if to_parse:
            result = await self.ctx.parser.parse(msg, new, to_parse)
            fallback, skipped = result.fallback, result.skipped
            await self._notice_fallback(fallback)
            for d in result.drafts:
                # a groupmate's line (quiet) is written only as the model dated it: never «как есть», undated
                if quiet and (d.item.start_at is None or d.item.meta.get("fallback")):
                    continue
                if quiet:  # a groupmate's word is his, not the owner's level
                    d.item.meta.pop(importance.KEY, None)
                drafts_by_seg.setdefault(d.segment.idx, []).append(d)

        new_items: list[Item] = []
        adopted: list[Item] = []
        closed: list[tuple[Item, bool]] = []  # (item, struck through) moved to done by this edit
        struck = {o.hash for o, _ in diff.closed}
        rewrite = len(diff.removed) > REWRITE  # a new week's plan, not a burst of done work
        occurrences: list[Item] = []
        # Items and the segment snapshot are saved together: a crash never leaves lines without cards.
        async with self.ctx.actions.group("create" if new_message else "edit", actor="bot") as g:
            for seg in diff.removed + [o for o, _ in diff.closed]:
                for item in await self.ctx.items.by_line(msg.chat_id, msg.msg_id, seg.hash):
                    outcome = await self._close(g, item, struck=seg.hash in struck, was_struck=seg.struck,
                                                rewrite=rewrite, retract=retract)
                    if outcome == "done":
                        closed.append((item, seg.hash in struck))
                    elif outcome == "occurrence":
                        occurrences.append(item)
            for old_seg, new_seg in diff.closed:
                await self._rehash(g, msg, old_seg, new_seg)
            for old_seg, new_seg in diff.reopened:
                for item in await self.ctx.items.by_line(msg.chat_id, msg.msg_id, old_seg.hash):
                    if item.status in (ItemStatus.DONE, ItemStatus.DROPPED):
                        await g.save(item, item.copy(status=ItemStatus.ACTIVE, source_line_hash=new_seg.hash), "reopen")
                        if item.status == ItemStatus.DONE and item.id:  # struck by mistake: not done after all
                            await self.ctx.plan_events.forget_last(PlanEventKind.DAY_CLOSED, item.id)
            for old_seg, new_seg in diff.changed + retry:
                # Without the LLM a changed line keeps its items as they are (only the link moves).
                drafts = [] if fallback else drafts_by_seg.get(new_seg.idx, [])
                new_items += await self._apply_change(g, msg, old_seg, new_seg, drafts,
                                                      fallback_day=today if fallback else None, retract=retract,
                                                      keep_twins=keep_twins, adopted=adopted)
            for seg in diff.added:
                for d in drafts_by_seg.get(seg.idx, []):
                    item, created = await self._create_or_adopt(g, d.item, "create", keep_twins=keep_twins,
                                                                twins_in=twins_in)
                    (new_items if created else adopted).append(item)
            await self.ctx.messages.replace_segments(msg.chat_id, msg.msg_id, new)
        if not quiet:
            await self.show_cards(msg, new_items, fallback=fallback, tracked=new_items + adopted)
        for item in occurrences:  # a struck routine: today's occurrence is done, the series lives on
            await self.ctx.bus.publish(ItemEvent("occurrence_done", item))
        if closed:  # the praise feature listens; the bus never lets a handler break the edit
            await self.ctx.bus.publish(LinesClosed(msg.topic, closed))
        return Recorded(new_items, adopted, g.id if g.changes else None, fallback, skipped=skipped)

    # --- helpers --------------------------------------------------------------

    async def _store(self, msg: IncomingMessage) -> None:
        await self.ctx.messages.upsert(msg, store_text=msg.topic not in NO_LLM_ROLES)

    async def route(self, msg: IncomingMessage, *, skip: Feature | None = None) -> tuple[IncomingMessage, bool]:
        """The features' routes in priority order: (the message with its real topic, consumed). A later feature
        sees the topic an earlier one found (rhythm reads an answer routed from General)."""
        for feature in self.ctx.features:
            if feature is skip:
                continue
            route = await feature.pre_intake(self.ctx, msg)
            if route is None:
                continue
            if route.topic is not None and route.topic != msg.topic:
                msg = replace(msg, topic=route.topic)
            if route.consumed:
                return msg, True
        return msg, False

    async def _store_and_consume(self, msg: IncomingMessage, *, chat: bool = False
                                 ) -> tuple[IncomingMessage, bool]:
        """Routed first, stored after: the assistant reads notes by their real topic (docs: no text). A message
        in a topic the bot does not read is not stored, not parsed."""
        if msg.topic in IGNORED_ROLES:
            await self._store(msg)
            return msg, True
        msg, consumed = await self.route(msg)
        if not chat and not consumed and not reads(msg.topic):
            return msg, True
        await self._store(msg)
        return msg, consumed or await self._core_consumed(msg, chat=chat)

    async def _kept_as_is(self, msg: IncomingMessage, seg: Segment, today: str) -> bool:
        """The line's items were saved without the LLM (limit or error) and not retried today."""
        return any(i.status in (ItemStatus.ACTIVE, ItemStatus.PROPOSED) and i.meta.get("fallback") not in (None, today)
                   for i in await self.ctx.items.by_line(msg.chat_id, msg.msg_id, seg.hash))

    def _segment(self, msg: IncomingMessage) -> list[Segment]:
        return segment_message(msg.text, msg.struck, whole=msg.topic in NOTE_ROLES)

    async def _core_consumed(self, msg: IncomingMessage, *, chat: bool = False) -> bool:
        """After the features: the glossary message; docs never reaches the parser. The glossary is only his own
        message in itmo: lines the chat with the bot files (a forward, a groupmate's news) are the model's answer
        to someone else's text and never touch it, nor match glossary_msg_id (a chat's own message ids)."""
        if not chat and await self._maybe_glossary(msg):
            return True
        return msg.topic in NO_LLM_ROLES

    async def _maybe_glossary(self, msg: IncomingMessage) -> bool:
        glossary_msg = await self.ctx.kv.get("glossary_msg_id")
        is_source = glossary_msg == msg.msg_id
        if not is_source and not (msg.topic == "itmo" and is_glossary_message(msg.text)):
            return False
        entries = parse_glossary(msg.text)
        if not entries or not is_glossary_message(msg.text):
            if is_source and not entries:
                await self.ctx.kv.set("glossary_msg_id", None)  # it is a plan message now
            return False  # a mixed message: its lines are parsed as usual
        before = await self.ctx.glossary.all()
        await self.ctx.glossary.upsert_many(entries, source="pinned")
        await self.ctx.kv.set("glossary_msg_id", msg.msg_id)
        if any(before.get(k) != v for k, v in entries.items()):  # only real changes, never on a re-read
            await self.ctx.tg.send(
                f"Словарь сокращений обновлён: {len(entries)} шт.", thread_id=msg.thread_id, reply_to=msg.msg_id,
                chat_id=msg.chat_id,
            )
        return True

    async def _notice_fallback(self, reason: str | None) -> None:
        if reason not in ("budget", "pools") or not self.ctx.runs_instance:  # the process host; a guest: his receipt
            return
        day = self.ctx.clock.today().isoformat()
        key = f"state:{reason}_notice_day"
        if await self.ctx.kv.get(key) == day:
            return
        await self.ctx.kv.set(key, day)
        if reason == "budget":
            await self.ctx.tg.send(BUDGET_NOTICE, thread_id=await self.ctx.topics.thread_for("summary"))
        else:
            anthropic = "anthropic" in (getattr(self.ctx.llm, "paid_order", None) or [])
            await self.ctx.tg.send(ANTHROPIC_NOTICE if anthropic else POOLS_NOTICE,
                                   thread_id=await self.ctx.bot_thread())

    async def show_cards(
        self, msg: IncomingMessage, items: list[Item], fallback: str | None = None, tracked: list[Item] | None = None
    ) -> None:
        """One quiet reaction on the source message. `tracked` adds lines matched to items the bot already had."""
        if items or tracked:
            await self.ctx.tg.react(msg.msg_id, "🤔" if fallback else "👌", chat_id=msg.chat_id)

    async def _create_or_adopt(
        self, g: Group, item: Item, action: str | None = None, *, keep_twins: bool = False,
        twins_in: Callable[[Item], bool] | None = None,
    ) -> tuple[Item, bool]:
        """A line the owner already wrote in another message (a copy, a re-pinned plan) is the same item:
        it moves to this message, so later edits here update it. Returns (item, created).
        keep_twins (a file, a line from the chat): the twin is the item and stays in its own message."""
        twin = await find_twin(self.ctx, item, among=twins_in)
        if twin is None:
            return await g.save(None, item.copy(status=ItemStatus.ACTIVE), action), True
        if keep_twins:
            return twin, False
        moved = twin.copy(
            source_chat_id=item.source_chat_id, source_msg_id=item.source_msg_id,
            source_thread_id=item.source_thread_id, source_line_hash=item.source_line_hash,
        )
        if twin.start_at is not None and _untimed(twin) and _untimed(item) and not same_title(twin.title, item.title) \
                and fuller(twin, item) is item:  # «кр по матану» takes «матан» that day; a deadline stays one
            moved = moved.copy(title=item.title, subject=item.subject or twin.subject,
                               type=twin.type if twin.type == ItemType.DEADLINE else item.type)
        if twin.all_day and not item.all_day and item.start_at is not None:  # the copy names the time
            moved = moved.copy(start_at=item.start_at, end_at=item.end_at, all_day=False, type=item.type)
        if twin.status == ItemStatus.PROPOSED:  # his own line takes a waiting draft: it is his now
            moved = moved.copy(status=ItemStatus.ACTIVE)
        return await g.save(twin, moved, "edit"), False

    async def _close(self, g: Group, item: Item, *, struck: bool = False, was_struck: bool = False,
                     rewrite: bool = False, retract: bool = False) -> str | None:
        """What a deleted or struck-out line means for its item:
        - a routine struck out: today's occurrence is done, the series stays («occurrence»);
        - a routine deleted: the series is dropped; deleted after being struck: just tidying, nothing changes;
        - a one-off struck out, or deleted when due within a few days / undated: done («done»);
        - a far deadline deleted: dropped, it was cancelled rather than done;
        - many lines gone at once: a rewrite of the plan — done without counting it as work;
        - retract (a deed edited out of a chat message): taken back, dropped — never done."""
        if item.status == ItemStatus.PROPOSED or (retract and not struck and item.status == ItemStatus.ACTIVE):
            await g.save(item, item.copy(status=ItemStatus.DROPPED), "edit_remove")
            return None
        if item.status != ItemStatus.ACTIVE:
            return None
        planned = item.start_at.date() if item.start_at else None
        if item.meta.get("rrule"):
            if struck:
                return "occurrence"
            if not was_struck:
                await g.save(item, item.copy(status=ItemStatus.DROPPED), "drop")
            return None
        far = planned is not None and planned > self.ctx.clock.today() + DONE_AHEAD
        if not struck and far and item.type == ItemType.DEADLINE:
            await g.save(item, item.copy(status=ItemStatus.DROPPED), "drop")
            await g.fact(PlanEventKind.DROPPED, item.id, planned, {"via": "edit"})
            return None
        await g.save(item, item.copy(status=ItemStatus.DONE), "done")
        if rewrite and not struck:
            return None
        await g.fact(PlanEventKind.DAY_CLOSED, item.id, planned, {"via": "edit"})
        return "done"

    async def _rehash(self, g: Group, msg: IncomingMessage, old: Segment, new: Segment) -> None:
        if old.hash == new.hash:
            return
        for item in await self.ctx.items.by_line(msg.chat_id, msg.msg_id, old.hash):
            await g.save(item, item.copy(source_line_hash=new.hash), "edit")

    async def _apply_change(
        self, g: Group, msg: IncomingMessage, old: Segment, new: Segment, drafts: list[Draft],
        fallback_day: str | None = None, retract: bool = False, keep_twins: bool = False,
        adopted: list[Item] | None = None,
    ) -> list[Item]:
        """Update the same items in place; extra drafts become new items, missing ones are closed.
        keep_twins: an extra draft matching an open item leaves it in its own message (added to `adopted`).

        A draft without a date keeps the item's date: a typo fix must not wipe a date set with a button.
        """
        existing = [i for i in await self.ctx.items.by_line(msg.chat_id, msg.msg_id, old.hash)
                    if i.status != ItemStatus.DROPPED]
        created: list[Item] = []
        if not drafts:
            for item in existing:
                updated = item.copy(source_line_hash=new.hash)
                if fallback_day:  # still without the LLM: try again on a later day
                    updated.meta["fallback"] = fallback_day
                else:
                    updated.meta.pop("fallback", None)
                await g.save(item, updated, "edit")
            return created
        for i, draft in enumerate(drafts):
            if i < len(existing):
                item = existing[i]
                d = draft.item
                dates = {"start_at": d.start_at, "end_at": d.end_at, "all_day": d.all_day} if d.start_at else {}
                explicit = bool(_EXPLICIT_DATE_RE.search(new.text))
                if (d.start_at and item.start_at and not _YEAR_RE.search(new.text)
                        and (d.start_at.month, d.start_at.day) == (item.start_at.month, item.start_at.day)
                        and d.start_at.year != item.start_at.year):  # a reworded old line keeps its year
                    shift = item.start_at.year - d.start_at.year
                    dates = {"start_at": d.start_at.replace(year=d.start_at.year + shift),
                             "end_at": d.end_at.replace(year=d.end_at.year + shift) if d.end_at else None,
                             "all_day": d.all_day}
                if old.day is not None and new.day is None and not d.start_at and not explicit:
                    dates = {"start_at": None, "end_at": None, "all_day": False}  # moved out of a day header
                stage_named = any(w in new.text.lower() and w not in old.text.lower() for w in _STAGE_WORDS)
                updated = item.copy(
                    type=d.type, title=d.title, subject=d.subject or item.subject,
                    stage=d.stage if stage_named and d.stage else (item.stage or d.stage),
                    source_line_hash=new.hash, **dates,
                )
                updated.meta["confidence"] = d.meta.get("confidence")
                updated.meta.pop("fallback", None)
                if d.meta.get(importance.KEY):  # a word added in the edit; one edited out keeps the level he set
                    updated.meta[importance.KEY] = d.meta[importance.KEY]
                if d.meta.get("rrule"):
                    updated.meta.update(rrule=d.meta["rrule"], routine=True)
                elif updated.meta.get("routine"):  # the «каждую ...» was edited out: back to a one-off
                    updated.meta.pop("rrule", None)
                    updated.meta.pop("routine", None)
                await g.save(item, updated, "edit")
            else:
                item, made = await self._create_or_adopt(g, draft.item, "create", keep_twins=keep_twins)
                if made:
                    created.append(item)
                elif adopted is not None:
                    adopted.append(item)
        for item in existing[len(drafts):]:
            await self._close(g, item, retract=retract)
        return created


def _untimed(item: Item) -> bool:
    return item.start_at is None or item.all_day
