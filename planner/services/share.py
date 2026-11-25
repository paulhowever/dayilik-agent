"""Who sees an item of the owner's: the mark `meta.share`, a list of circle names.

Empty or absent is «only his». The mark lives in `meta`, so the journal snapshot carries it: /undo and «Не то» take
a share back with the item. Both writes go through ctx.actions (journal, calendar, bus)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from planner.models import Item, ItemStatus, ItemType

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.repo.journal import JournalEntry

GROUPMATES = "группа"  # the built-in circle: its exit is the groupmates' chat as well as their private chats
SHARE_DEFAULTS = ("auto", "button")  # setting share_default: what an item the owner wrote in itmo is born with
KINDS = (ItemType.TASK, ItemType.DEADLINE, ItemType.EVENT)


def shared_with(item: Item) -> list[str]:
    value = item.meta.get("share")
    return [str(c) for c in value] if isinstance(value, list) else []


def marked(item: Item, circle: str = GROUPMATES) -> bool:
    return circle in shared_with(item)


def can(item: Item) -> bool:
    return (item.topic == "itmo" and item.status == ItemStatus.ACTIVE and item.type in KINDS
            and not item.meta.get("schedule_key") and not item.meta.get("rrule"))


async def by_button(ctx: AppContext) -> bool:
    """The owner shares by the button: there is the groupmates' chat and nothing of his goes there by itself
    (share_default; any value but «auto» is the private one)."""
    return ctx.group_chat is not None and await ctx.kv.get("share_default") != "auto"


def keep(target: Item, current: Item, entry: JournalEntry) -> None:
    """/undo of a change that is not a share: the snapshot holds the mark of its time (older than the share, or than
    its taking back), the item keeps the one it has now."""
    before, after = entry.before or {}, entry.after or {}
    if (before.get("meta") or {}).get("share") == (after.get("meta") or {}).get("share"):
        target.meta = _marked(target, shared_with(current)).meta


def _marked(item: Item, circles: list[str]) -> Item:
    meta = dict(item.meta)
    if circles:
        meta["share"] = circles
    else:
        meta.pop("share", None)
    return item.copy(meta=meta)


async def _set(ctx: AppContext, items: list[Item], circle: str, on: bool, action: str, *,
               group_id: str | None = None, background: bool = False) -> list[Item]:
    out: list[Item] = []
    async with ctx.actions.group(action, "bot" if background else "user", group_id=group_id,
                                 background=background) as g:
        for item in items:
            assert item.id is not None
            current = await ctx.actions.get(item.id)
            have = shared_with(current)
            want = [*have, circle] if on and circle not in have else [c for c in have if on or c != circle]
            out.append(current if want == have else await g.save(current, _marked(current, want), action))
    return out


async def share(ctx: AppContext, items: list[Item], circle: str, *, group_id: str | None = None,
                background: bool = False) -> list[Item]:
    return await _set(ctx, items, circle, True, "share", group_id=group_id, background=background)


async def unshare(ctx: AppContext, items: list[Item], circle: str, *, group_id: str | None = None) -> list[Item]:
    return await _set(ctx, items, circle, False, "unshare", group_id=group_id)
