
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.context import AppContext

FIRST_RECEIPT = ("<i>Понял не так — жми «Не то», запись исчезнет. Пиши как удобно, своими словами, хоть пачкой "
                 "сообщений.</i>")
# about his deeds and deadlines, never classes: a guest may be no student
FIRST_ANSWER = "<i>Спрашивать можно и про дела и дедлайны: «что завтра?», «какие дедлайны на неделе?»</i>"
KEYS = {FIRST_RECEIPT: "state:hint_receipt", FIRST_ANSWER: "state:hint_answer"}


async def once(ctx: AppContext, hint: str) -> str:
    if ctx.runs_instance:
        return ""
    key = KEYS[hint]
    if await ctx.kv.get(key):
        return ""
    await ctx.kv.set(key, True)
    return f"\n\n{hint}"
