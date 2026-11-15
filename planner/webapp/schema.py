
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from planner.services import rights
from planner.settings import REGISTRY, kind_of

if TYPE_CHECKING:
    from planner.context import AppContext


def keys_of(ctx: AppContext) -> list[str]:
    return [k for k in rights.visible_keys(ctx) if k in REGISTRY]


def fields_of(ctx: AppContext) -> list[dict[str, str]]:
    out = []
    for key in keys_of(ctx):
        spec = REGISTRY[key]
        out.append({"key": key, "title": spec.title, "kind": kind_of(spec), "screen": spec.screen,
                    "group": spec.group, "doc": spec.doc})
    return out


async def values_of(ctx: AppContext) -> dict[str, Any]:
    """His own values from his own base, for his keys only."""
    return {key: await ctx.kv.get(key) for key in keys_of(ctx)}
