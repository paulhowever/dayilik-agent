
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.context import AppContext

FIRST_RECEIPT = ("<i>Понял не так — жми «Не то», запись исчезнет. Пиши как удобно, своими словами, хоть пачкой "
                 "сообщений.</i>")
# about his deeds and deadlines, never classes: a guest may be no student
FIRST_ANSWER = "<i>Спрашивать можно и про дела и дедлайны: «что завтра?», «какие дедлайны на неделе?»</i>"
EMPTY_MORNING = "…"
KEYS = {FIRST_RECEIPT: "state:hint_receipt", FIRST_ANSWER: "state:hint_answer",
        EMPTY_MORNING: "state:hint_empty_morning"}
# kv days shared by the access welcome and the morning job (core and a feature meet only through these keys)
MORNING_EMPTY_DAY = "state:morning_empty_day"  # the day (ISO) a scheduled morning found the plan empty
WELCOMED_DAY = "state:welcomed_day"  # the day (ISO) of his «Согласен»: his first morning is the welcome's, not a hint's


async def once(ctx: AppContext, hint: str) -> str:
    if ctx.runs_instance:
        return ""
    key = KEYS[hint]
    if await ctx.kv.get(key):
        return ""
    await ctx.kv.set(key, True)
    return f"\n\n{hint}"
