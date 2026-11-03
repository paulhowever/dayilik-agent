
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.context import AppContext

FIRST_RECEIPT = ("<i>Понял не так — жми «Не то», запись исчезнет. Пиши как удобно, своими словами, хоть пачкой "
                 "сообщений.</i>")
FIRST_ANSWER = "…"
KEYS = {FIRST_RECEIPT: "state:hint_receipt", FIRST_ANSWER: "state:hint_answer"}


async def once(ctx: AppContext, hint: str) -> str:
    if ctx.is_main:
        return ""
    key = KEYS[hint]
    if await ctx.kv.get(key):
        return ""
    await ctx.kv.set(key, True)
    return f"\n\n{hint}"
