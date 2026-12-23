"""The one way to write a setting: store it, journal it for /undo, re-arm the jobs, run the hooks of its key."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from planner.context import AppContext

_BATCH: ContextVar[str | None] = ContextVar("setting_batch", default=None)


@contextmanager
def one_group() -> Iterator[None]:
    """Every save inside is one journal group, so one /undo takes the whole batch back (a file's «Добавить», in the
    chat and in the Mini App). A background save keeps its own «job:» group."""
    token = _BATCH.set(_BATCH.get() or uuid4().hex)
    try:
        yield
    finally:
        _BATCH.reset(token)


async def save_setting(ctx: AppContext, key: str, value: object, *, background: bool = False) -> list[str]:
    """The value stored and the jobs moved to it; the warnings of the key's hooks about what it means.

    The value is validated by the caller (planner.settings.validate_setting), each in its own words. A change is one
    journal group, so /undo takes it back; a background job's write (background=True) is a «job:» group /undo
    skips. The journal keeps the key and the two values only."""
    return await save_settings(ctx, {key: value}, background=background)


async def save_settings(ctx: AppContext, values: dict[str, object], *, background: bool = False) -> list[str]:
    """save_setting of several keys one answer changes: one journal group, so one /undo takes them all back."""
    async with ctx.actions.group("setting", "bot" if background else "user", background=background,
                                 group_id=None if background else _BATCH.get()) as g:
        for key, value in values.items():
            before = await ctx.kv.get(key)
            await ctx.kv.set(key, value)
            if before != value:  # the same value again changes nothing /undo could take back
                await ctx.journal.add(g.id, "setting", None, {"key": key, "value": before},
                                      {"key": key, "value": value}, g.actor)
    return [note for key in values for note in await apply_setting(ctx, key)]


async def apply_setting(ctx: AppContext, key: str) -> list[str]:
    """After a setting's value changed (a save or its /undo): the jobs re-armed, the hooks of its key run."""
    if ctx.scheduler is not None:
        await ctx.scheduler.reschedule()
    notes = []
    for hook in ctx.setting_hooks.get(key, []):
        note = await hook(ctx)  # e.g. classes: the plan follows now, not on the next restart or Sunday
        if isinstance(note, str) and note:  # a warning about what the new value means
            notes.append(note)
    return notes
