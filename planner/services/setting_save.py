
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.context import AppContext


async def save_setting(ctx: AppContext, key: str, value: object) -> list[str]:
    await ctx.kv.set(key, value)
    if ctx.scheduler is not None:
        await ctx.scheduler.reschedule()
    notes = []
    for hook in ctx.setting_hooks.get(key, []):
        note = await hook(ctx)  # e.g. classes: the plan follows now, not on the next restart or Sunday
        if isinstance(note, str) and note:  # a warning about what the new value means
            notes.append(note)
    return notes
