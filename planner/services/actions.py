"""Every change to an item goes through here: journaled in groups, synced to the calendar, undoable."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import fields
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from planner.cal.sync import SYNC_KEYS, keep_sync_meta
from planner.models import Item, ItemStatus, ItemType, PlanEventKind, Stage
from planner.services import share
from planner.services.bus import ItemEvent
from planner.services.setting_save import apply_setting
from planner.text.dates import TimeInput
from planner.text.deadlines import deadline_kind, task_title

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.repo.journal import JournalEntry

log = logging.getLogger(__name__)

NEXT_STAGE = {Stage.DO.value: Stage.DEFEND.value, Stage.DEFEND.value: Stage.UPLOAD.value}
_VOLATILE = {"updated_at", "created_at"}


class ItemNotFound(LookupError):
    pass


class StaleItem(RuntimeError):
    """A save whose `before` is not the row any more: someone changed the item after the caller read it."""


def _same(a: Item, b: Item) -> bool:
    sa, sb = a.snapshot(), b.snapshot()
    return {k: v for k, v in sa.items() if k not in _VOLATILE} == {k: v for k, v in sb.items() if k not in _VOLATILE}


def _planned_for(item: Item) -> date | None:
    return item.start_at.date() if item.start_at else None


class Group:
    """One user-visible action. All item writes inside share a journal group_id."""

    def __init__(self, ctx: AppContext, action: str, actor: str, *, group_id: str | None = None,
                 background: bool = False) -> None:
        self.ctx = ctx
        # A background job's group (a sync, dedupe, the evening rollover) is marked «job:»: /undo skips it.
        self.id = group_id or ("job:" if background else "") + uuid4().hex
        self.action = action
        self.actor = actor
        self.background = background
        self.changes: list[tuple[str, Item | None, Item]] = []

    async def save(self, before: Item | None, after: Item, action: str | None = None) -> Item:
        """`after` is written only over the row `before` describes (checked inside the group's transaction): a sync
        that read the plan before the owner's ✅ must not write the old status back. A background job skips the item
        until its next round; anyone else gets StaleItem."""
        kind = action or self.action
        if before is None:
            saved = await self.ctx.items.insert(after)
        elif _same(before, after):
            return before
        else:
            current = await self.ctx.items.get(before.id) if before.id is not None else None
            if current is None or not _same(current, before):
                if not self.background:
                    raise StaleItem(before.id)
                log.info("%s: item %s changed since it was read, skipped this round", self.action, before.id)
                return current or before
            saved = await self.ctx.items.update(after)
        await self.ctx.journal.add(
            self.id, kind, saved.id, before.snapshot() if before else None, saved.snapshot(), self.actor
        )
        self.changes.append((kind, before, saved))
        return saved

    async def fact(self, kind: PlanEventKind, item_id: int | None, planned_for: date | None = None,
                   meta: dict[str, Any] | None = None) -> None:
        """A plan-vs-fact record tied to this group: undoing the group takes it back."""
        await self.ctx.plan_events.add(kind, item_id, planned_for, meta, group_id=self.id)

    async def restore(self, target: Item) -> Item:
        saved = await self.ctx.items.restore(target)
        await self.ctx.journal.add(self.id, "undo", saved.id, None, saved.snapshot(), self.actor)
        self.changes.append(("undo", None, saved))
        return saved


class Actions:
    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    @asynccontextmanager
    async def group(self, action: str, actor: str = "user", *, background: bool = False,
                    group_id: str | None = None) -> AsyncIterator[Group]:
        """group_id: join an existing group (a consequence of the owner's action is undone together with it)."""
        g = Group(self.ctx, action, actor, group_id=group_id, background=background)
        async with self.ctx.db.transaction():
            yield g
        await self._after(g)

    async def _after(self, g: Group) -> None:
        """Side effects outside the DB transaction: calendar, cards, bus."""
        latest: dict[int, tuple[str, Item | None, Item]] = {}
        for kind, before, item in g.changes:
            assert item.id is not None
            first_before = latest[item.id][1] if item.id in latest else before
            latest[item.id] = (kind, first_before, item)
        for kind, before, item in latest.values():
            try:
                item = await self.ctx.calendar.reconcile(item)
                await self.ctx.cards.refresh(item)
            except Exception:
                # One failed side effect (flood control, a deleted card) must not stop the others.
                log.exception("side effects failed for item %s", item.id)
            await self.ctx.bus.publish(ItemEvent(kind, item, before, group_id=g.id))

    async def get(self, item_id: int) -> Item:
        item = await self.ctx.items.get(item_id)
        if item is None:
            raise ItemNotFound(item_id)
        return item

    # --- lifecycle ------------------------------------------------------------

    async def propose(self, drafts: list[Item], actor: str = "bot") -> list[Item]:
        async with self.group("create", actor) as g:
            created = [await g.save(None, d) for d in drafts]
        return created

    async def _set_status(self, item_id: int, status: ItemStatus, action: str, actor: str) -> Item:
        async with self.group(action, actor) as g:
            item = await self.get(item_id)
            saved = await g.save(item, item.copy(status=status))
        return saved

    async def accept(self, item_id: int, actor: str = "user") -> Item:
        return await self._set_status(item_id, ItemStatus.ACTIVE, "accept", actor)

    async def reject(self, item_id: int, actor: str = "user") -> Item:
        item = await self._set_status(item_id, ItemStatus.DROPPED, "reject", actor)
        # Only an explicit reject counts against the auto-add statistics (lines removed in edits don't).
        for card in await self.ctx.cards_repo.for_item(item_id):
            if card.state == "shown":
                await self.ctx.cards_repo.set_state(card.id, "rejected")
        return item

    async def done(self, item_id: int, actor: str = "user", expected_stage: str | None = None, *,
                   close: bool = False, group_id: str | None = None) -> Item:
        """Done; study items with a stage advance сделать -> задефать -> залить first (close: straight to done).

        expected_stage guards double taps ("" = no stage); None skips the check. Closing one deadline of a
        «…, мягкий дд» / «…, хард дд» pair closes the other in the same group (one /undo returns both).
        group_id: join a group (several deeds of one «Да» are one /undo).
        """
        async with self.group("done", actor, group_id=group_id) as g:
            item = await self.get(item_id)
            if expected_stage is not None and (item.stage or "") != expected_stage:
                return item
            if not close and item.stage in NEXT_STAGE and item.status == ItemStatus.ACTIVE:
                saved = await g.save(item, item.copy(stage=NEXT_STAGE[item.stage]), "stage")
                await g.fact(
                    PlanEventKind.STAGE_CHANGED, item.id, _planned_for(item), {"from": item.stage, "to": saved.stage}
                )
            else:
                saved = await g.save(item, item.copy(status=ItemStatus.DONE))
                if item.status == ItemStatus.ACTIVE:
                    await g.fact(PlanEventKind.DAY_CLOSED, item.id, _planned_for(item))
                    for twin in await self.twins(item):
                        await g.save(twin, twin.copy(status=ItemStatus.DONE))
                        await g.fact(PlanEventKind.DAY_CLOSED, twin.id, _planned_for(twin))
        return saved

    async def twins(self, item: Item) -> list[Item]:
        """The other half of a «…, мягкий дд» / «…, хард дд» pair: open items of the same task, subject and topic."""
        task = task_title(item.title).casefold()
        if not task or not deadline_kind(item.title):
            return []
        return [i for i in await self.ctx.items.query(statuses=[ItemStatus.ACTIVE])
                if i.id != item.id and i.subject == item.subject and i.topic == item.topic
                and deadline_kind(i.title) and task_title(i.title).casefold() == task]

    async def drop(self, item_id: int, actor: str = "user") -> Item:
        async with self.group("drop", actor) as g:
            item = await self.get(item_id)
            saved = await g.save(item, item.copy(status=ItemStatus.DROPPED))
            if item.status == ItemStatus.ACTIVE:
                await g.fact(PlanEventKind.DROPPED, item.id, _planned_for(item))
        return saved

    # --- dates ----------------------------------------------------------------

    def _at(self, day: date, t: time | None) -> datetime:
        return datetime.combine(day, t or time(), tzinfo=self.ctx.clock.tz)

    async def set_date(self, item_id: int, day: date, actor: str = "user") -> Item:
        async with self.group("set_date", actor) as g:
            item = await self.get(item_id)
            saved = await g.save(item, item.copy(**self._dated(item, day)))
        return saved

    def _dated(self, item: Item, day: date) -> dict[str, Any]:
        """The changes that put item on day: an undated one all day, a dated one at its own time."""
        if item.start_at is None:
            return {"start_at": self._at(day, None), "all_day": True, "end_at": None}
        start = self.ctx.clock.local(item.start_at)
        delta = self._at(day, start.timetz().replace(tzinfo=None)) - start
        return {"start_at": start + delta, "end_at": item.end_at + delta if item.end_at else None}

    async def set_time(self, item_id: int, ti: TimeInput, actor: str = "user") -> Item:
        async with self.group("set_time", actor) as g:
            item = await self.get(item_id)
            day = self.ctx.clock.local(item.start_at).date() if item.start_at else self.ctx.clock.today()
            if ti.all_day:
                changed = item.copy(start_at=self._at(day, None), end_at=None, all_day=True)
            else:
                changed = item.copy(
                    start_at=self._at(day, ti.start), end_at=self._at(day, ti.end) if ti.end else None, all_day=False
                )
            saved = await g.save(item, changed)
        return saved

    async def postpone(self, item_id: int, days: int = 1, actor: str = "user", *, background: bool = False) -> Item:
        """Move by `days`, but never leave the item in the past (an overdue item lands on today at least)."""
        async with self.group("postpone", actor, background=background) as g:
            item = await self.get(item_id)
            today = self.ctx.clock.today()
            if item.start_at is None:
                changed = item.copy(start_at=self._at(today + timedelta(days=days), None), all_day=True)
            else:
                start = self.ctx.clock.local(item.start_at)
                target = max(start.date() + timedelta(days=days), today)
                shift = target - start.date()
                changed = item.copy(start_at=start + shift,
                                    end_at=item.end_at + shift if item.end_at else None)
            changed.meta["rolled_over"] = int(item.meta.get("rolled_over", 0)) + 1
            saved = await g.save(item, changed)
            await g.fact(PlanEventKind.ROLLED_OVER, item.id, _planned_for(item), {"days": days})
        return saved

    async def move(self, item_id: int, *, topic: str | None = None, undated: bool = False, day: date | None = None,
                   actor: str = "user") -> Item:
        """Another plan topic, another day and/or no date: the same item (its source line, its journal), in one
        group for /undo. An undated deadline or event is a plain task: «до …» without a day says nothing."""
        async with self.group("move", actor) as g:
            item = await self.get(item_id)
            changes: dict[str, Any] = {"topic": topic} if topic else {}
            if day is not None:
                changes.update(self._dated(item, day))
            elif undated:
                changes.update(start_at=None, end_at=None, all_day=False)
                if item.type in (ItemType.DEADLINE, ItemType.EVENT):
                    changes["type"] = ItemType.TASK
            saved = await g.save(item, item.copy(**changes))
        return saved

    async def update(self, item_id: int, actor: str = "user", action: str = "update", *, group_id: str | None = None,
                     **changes: Any) -> Item:
        async with self.group(action, actor, group_id=group_id) as g:
            item = await self.get(item_id)
            saved = await g.save(item, item.copy(**changes))
        return saved

    # --- undo -----------------------------------------------------------------

    async def undo(self, *, group_id: str | None = None, item_id: int | None = None) -> list[Item]:
        """The items restored by _undo (a setting it puts back is not one of them)."""
        return (await self._undo(group_id=group_id, item_id=item_id))[0]

    async def undo_last(self) -> tuple[list[Item], list[str], list[str], list[Item]]:
        """/undo: the owner's last action taken back; the items restored, the keys of the settings put back, those
        left as they are because something wrote them after the change, and the items left as they are for
        the same reason."""
        return await self._undo()

    async def _undo(self, *, group_id: str | None = None,
                    item_id: int | None = None) -> tuple[list[Item], list[str], list[str], list[Item]]:
        """Revert the latest (or given) action group, restoring each item's state (and a setting's value) before it.

        With item_id only that item's part of the group is reverted, so ↩️ on one card never touches
        other items changed by the same edit. Only what the action changed goes back: a field written since by
        someone else (a background sync) stays, and an item whose changed field was written again stays whole.
        """
        restored: dict[int, Item] = {}
        settings: list[str] = []
        stale: list[str] = []
        kept: dict[int, Item] = {}
        async with self.group("undo", "user") as g:
            # The group and its entries are read inside the transaction: two /undo at once undo two actions (or one
            # and nothing), never the same group twice.
            gid = group_id or await self.ctx.journal.last_group(item_id)
            if gid is None:
                return [], [], [], []
            entries = [
                e for e in await self.ctx.journal.entries(gid)
                if not e.undone and (e.item_id is not None or e.action == "setting")
                and (item_id is None or e.item_id == item_id)
            ]
            # decided per item over the group's whole change before anything is written, so an item is either
            # taken back or left as it is, never half
            for iid in dict.fromkeys(e.item_id for e in entries if e.item_id is not None):
                own = [e for e in entries if e.item_id == iid]
                first, last = own[0].before, own[-1].after
                current = await self.ctx.items.get(iid)
                if first is not None and last is not None and current is not None \
                        and _written_since(first, last, current):
                    kept[iid] = current
            for entry in reversed(entries):
                if entry.item_id in kept:
                    continue
                if entry.action == "setting":  # the old value back; its hooks run after the transaction
                    assert entry.before is not None and entry.after is not None
                    if await self.ctx.kv.get(entry.after["key"]) != entry.after["value"]:
                        stale.append(entry.after["key"])  # written since — not his old value over the new one
                        continue
                    await self.ctx.kv.set(entry.before["key"], entry.before["value"])
                    await self.ctx.journal.add(g.id, "undo", None, None, entry.before, g.actor)
                    settings.append(entry.before["key"])
                    continue
                assert entry.item_id is not None
                current = await self.ctx.items.get(entry.item_id)
                if entry.before is None:
                    if current is not None:
                        restored[entry.item_id] = await g.save(
                            current, share.unmarked(current).copy(status=ItemStatus.DROPPED), "undo")
                    continue
                target = Item.from_snapshot(entry.before)
                if current is None:
                    target.meta.pop("calendar_hash", None)  # whatever the calendar holds now, push it again
                    restored[entry.item_id] = await g.restore(target)
                    continue
                if entry.after is not None:
                    target = _only_its_change(target, Item.from_snapshot(entry.after), current)
                # Keep the live calendar link and bookkeeping so reconcile can remove or update the real event.
                target.calendar_uid = current.calendar_uid
                # and its line: /undo takes back the item, not the message text, which still has the new line
                target.source_chat_id, target.source_msg_id = current.source_chat_id, current.source_msg_id
                target.source_thread_id, target.source_line_hash = current.source_thread_id, current.source_line_hash
                keep_sync_meta(target, current)
                share.keep(target, current, entry)  # who sees it: changed by its own action only
                _keep_course_words(target, current, entry)
                restored[entry.item_id] = await g.save(current, target, "undo")
            await self.ctx.journal.mark_undone_entries([e.id for e in entries])
            await self.ctx.plan_events.forget_group(gid, item_id)  # the week's numbers must not keep them
        for key in dict.fromkeys(settings):
            await apply_setting(self.ctx, key)  # the jobs and the hooks follow the old value, as on a save
        return list(restored.values()), list(dict.fromkeys(settings)), list(dict.fromkeys(stale)), list(kept.values())


# what /undo never weighs as the action's change: identity, timestamps, and the bookkeeping the undo keeps live
# anyway (calendar link and digest, the source line; meta is weighed key by key below)
_UNDO_LIVE = {"id", "uid", "created_at", "updated_at", "calendar_uid", "meta",
              "source_chat_id", "source_msg_id", "source_thread_id", "source_line_hash"}
_UNDO_LIVE_META = set(SYNC_KEYS)  # keep_sync_meta copies them from the live item
_MERGED_META = {"share", "hw"}  # share.keep and _keep_course_words merge them: never a reason to refuse
_FIELDS = tuple(f.name for f in fields(Item) if f.name not in _UNDO_LIVE)


def _meta_keys(before: Item, after: Item) -> set[str]:
    """The meta keys the action changed."""
    return {k for k in {*before.meta, *after.meta} - _UNDO_LIVE_META if before.meta.get(k) != after.meta.get(k)}


def _written_since(before: dict[str, Any], after: dict[str, Any], current: Item) -> bool:
    """A field (or meta key) the action changed holds another value now: someone wrote it after the action."""
    was, made = Item.from_snapshot(before), Item.from_snapshot(after)
    return any(getattr(was, f) != getattr(made, f) and getattr(current, f) != getattr(made, f) for f in _FIELDS) \
        or any(current.meta.get(k) != made.meta.get(k) for k in _meta_keys(was, made) - _MERGED_META)


def _only_its_change(target: Item, after: Item, current: Item) -> Item:
    """The item as it is now with only the action's own change taken back (`target` is the state before it): a field
    the action left alone keeps whatever was written since."""
    out = target.copy(**{f: getattr(current, f) for f in _FIELDS if getattr(target, f) == getattr(after, f)})
    meta = {k: v for k, v in current.meta.items() if k not in _UNDO_LIVE_META}
    for key in _meta_keys(target, after):
        if key in target.meta:
            meta[key] = target.meta[key]
        else:
            meta.pop(key, None)
    meta.update({k: v for k, v in target.meta.items() if k in _UNDO_LIVE_META})  # keep_sync_meta decides them
    out.meta = meta
    return out


COURSE_WORDS = ("title", "due", "done")  # the homework sync's words on a glued line


def _keep_course_words(target: Item, current: Item, entry: JournalEntry) -> None:
    """/undo of his own change to a glued line: the course's words on it stay the site's latest, not of its time."""
    was, now = target.meta.get("hw"), current.meta.get("hw")
    by_entry = ((entry.before or {}).get("meta") or {}).get("hw"), ((entry.after or {}).get("meta") or {}).get("hw")
    if not was or not now or was.get("uid") != now.get("uid"):
        return
    if any((h or {}).get("uid") != now["uid"] for h in by_entry):
        return
    target.meta = {**target.meta, "hw": {**{k: v for k, v in was.items() if k not in COURSE_WORDS},
                                         **{k: now[k] for k in COURSE_WORDS if k in now}}}
