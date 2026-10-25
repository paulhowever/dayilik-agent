"""Message -> segments -> drafts -> items + cards. Edits are applied line by line, without duplicates."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from planner.models import IncomingMessage, Item, ItemStatus
from planner.services.parse import Draft
from planner.text.diff import diff_segments
from planner.text.glossary import is_glossary_message, parse_glossary
from planner.text.segment import Segment, segment_message
from planner.topics import NO_LLM_ROLES, NOTE_ROLES

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.services.actions import Group

log = logging.getLogger(__name__)

BUDGET_NOTICE = (
    "Дневной лимит вызовов LLM исчерпан, до завтра работаю в режиме «только календарь»: "
    "…"
)


class Intake:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    # --- entry points ---------------------------------------------------------

    async def handle_message(self, msg: IncomingMessage) -> list[Item]:
        await self.ctx.messages.upsert(msg)
        if await self._consumed(msg):
            return []
        segments = self._segment(msg)
        await self.ctx.messages.replace_segments(msg.chat_id, msg.msg_id, segments)
        result = await self.ctx.parser.parse(msg, segments, list(segments))
        await self._notice_fallback(result.fallback)
        items = await self.ctx.actions.propose([d.item for d in result.drafts])
        await self._show_cards(msg, items)
        return items

    async def handle_edit(self, msg: IncomingMessage) -> None:
        stored = await self.ctx.messages.get(msg.chat_id, msg.msg_id)
        if stored is None:
            await self.handle_message(msg)
            return
        await self.ctx.messages.upsert(msg)
        if await self._consumed(msg):
            return
        old = await self.ctx.messages.segments(msg.chat_id, msg.msg_id)
        new = self._segment(msg)
        diff = diff_segments(old, new)
        if diff.is_empty:
            await self.ctx.messages.replace_segments(msg.chat_id, msg.msg_id, new)
            return

        to_parse = [n for _, n in diff.changed] + diff.added
        drafts_by_seg: dict[int, list[Draft]] = {}
        if to_parse:
            result = await self.ctx.parser.parse(msg, new, to_parse)
            await self._notice_fallback(result.fallback)
            for d in result.drafts:
                drafts_by_seg.setdefault(d.segment.idx, []).append(d)

        new_items: list[Item] = []
        async with self.ctx.actions.group("edit", actor="bot") as g:
            for seg in diff.removed + [o for o, _ in diff.closed]:
                for item in await self.ctx.items.by_line(msg.chat_id, msg.msg_id, seg.hash):
                    await self._close(g, item)
            for old_seg, new_seg in diff.closed:
                await self._rehash(g, msg, old_seg, new_seg)
            for old_seg, new_seg in diff.reopened:
                for item in await self.ctx.items.by_line(msg.chat_id, msg.msg_id, old_seg.hash):
                    if item.status in (ItemStatus.DONE, ItemStatus.DROPPED):
                        await g.save(item, item.copy(status=ItemStatus.ACTIVE, source_line_hash=new_seg.hash), "reopen")
            for old_seg, new_seg in diff.changed:
                new_items += await self._apply_change(g, msg, old_seg, new_seg, drafts_by_seg.get(new_seg.idx, []))
            for seg in diff.added:
                for d in drafts_by_seg.get(seg.idx, []):
                    new_items.append(await g.save(None, d.item, "create"))
        await self.ctx.messages.replace_segments(msg.chat_id, msg.msg_id, new)
        await self._show_cards(msg, new_items)

    # --- helpers --------------------------------------------------------------

    def _segment(self, msg: IncomingMessage) -> list[Segment]:
        return segment_message(msg.text, msg.struck, whole=msg.topic in NOTE_ROLES)

    async def _consumed(self, msg: IncomingMessage) -> bool:
        for feature in self.ctx.features:
            if await feature.pre_intake(self.ctx, msg):
                return True
        if await self._maybe_glossary(msg):
            return True
        return msg.topic in NO_LLM_ROLES

    async def _maybe_glossary(self, msg: IncomingMessage) -> bool:
        glossary_msg = await self.ctx.kv.get("glossary_msg_id")
        is_source = glossary_msg == msg.msg_id
        if not is_source and not (msg.topic == "itmo" and is_glossary_message(msg.text)):
            return False
        entries = parse_glossary(msg.text)
        if not entries:
            return is_source
        await self.ctx.glossary.upsert_many(entries, source="pinned")
        await self.ctx.kv.set("glossary_msg_id", msg.msg_id)
        if msg.edited_date is None:
            await self.ctx.tg.send(
                f"Словарь сокращений обновлён: {len(entries)} шт.", thread_id=msg.thread_id, reply_to=msg.msg_id,
                chat_id=msg.chat_id,
            )
        return True

    async def _notice_fallback(self, reason: str | None) -> None:
        if reason != "budget":
            return
        day = self.ctx.clock.today().isoformat()
        if await self.ctx.kv.get("budget_notice_day") == day:
            return
        await self.ctx.kv.set("budget_notice_day", day)
        await self.ctx.tg.send(BUDGET_NOTICE, thread_id=await self.ctx.topics.thread_for("summary"))

    async def _show_cards(self, msg: IncomingMessage, items: list[Item]) -> None:
        for item in items:
            auto = await self.ctx.cards.auto_enabled(item.category)
            await self.ctx.cards.show(item, chat_id=msg.chat_id, thread_id=msg.thread_id, reply_to=msg.msg_id)
            if auto:
                await self.ctx.actions.accept(item.id, actor="bot")  # type: ignore[arg-type]
                for card in await self.ctx.cards_repo.for_item(item.id):  # type: ignore[arg-type]
                    await self.ctx.db.execute("UPDATE cards SET auto = 1 WHERE id = ?", (card.id,))
                refreshed = await self.ctx.items.get(item.id)  # type: ignore[arg-type]
                if refreshed is not None:
                    await self.ctx.cards.refresh(refreshed)

    async def _close(self, g: Group, item: Item) -> None:
        if item.status == ItemStatus.PROPOSED:
            await g.save(item, item.copy(status=ItemStatus.DROPPED), "edit_remove")
        elif item.status == ItemStatus.ACTIVE:
            await g.save(item, item.copy(status=ItemStatus.DONE), "edit_remove")
            await self.ctx.plan_events.add("day_closed", item.id, item.start_at.date() if item.start_at else None,
                                           {"via": "edit"})

    async def _rehash(self, g: Group, msg: IncomingMessage, old: Segment, new: Segment) -> None:
        if old.hash == new.hash:
            return
        for item in await self.ctx.items.by_line(msg.chat_id, msg.msg_id, old.hash):
            await g.save(item, item.copy(source_line_hash=new.hash), "edit")

    async def _apply_change(
        self, g: Group, msg: IncomingMessage, old: Segment, new: Segment, drafts: list[Draft]
    ) -> list[Item]:
        existing = [i for i in await self.ctx.items.by_line(msg.chat_id, msg.msg_id, old.hash)
                    if i.status != ItemStatus.DROPPED]
        created: list[Item] = []
        if not drafts:
            for item in existing:
                await g.save(item, item.copy(source_line_hash=new.hash), "edit")
            return created
        for i, draft in enumerate(drafts):
            if i < len(existing):
                item = existing[i]
                d = draft.item
                updated = item.copy(
                    type=d.type, title=d.title, start_at=d.start_at, end_at=d.end_at, all_day=d.all_day,
                    subject=d.subject or item.subject, stage=item.stage or d.stage, source_line_hash=new.hash,
                )
                updated.meta["confidence"] = d.meta.get("confidence")
                await g.save(item, updated, "edit")
            else:
                created.append(await g.save(None, draft.item, "create"))
        for item in existing[len(drafts):]:
            await self._close(g, item)
        return created
