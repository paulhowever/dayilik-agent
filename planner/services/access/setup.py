
from __future__ import annotations

import asyncio
import logging
import re
from datetime import timedelta
from html import escape, unescape
from typing import TYPE_CHECKING, Any

from planner.services.access import wizard
from planner.services.setting_save import save_settings
from planner.settings import CALL_NAME_MAX, validate_setting
from planner.storage import log_tag
from planner.text.dates import fmt_day
from planner.text.guest_settings import FORMATS, time_of_day

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger("planner.services.access")

WAIT = 3.0  # seconds the example waits for the markets' sources; past them the screen says the block in words
TAG = re.compile(r"<[^>]+>")
BODY = "нужны time, name и markets"
MARKETS_SAID = "курс доллара и крипты"


async def is_open(ctx: AppContext) -> bool:
    """He agreed and has not finished: the wizard's step is neither absent (the owner, an old guest) nor DONE."""
    return await wizard.step(ctx) not in (None, wizard.DONE)


async def view(ctx: AppContext) -> dict[str, Any] | None:
    """The screen: his name (what he answered in the chat, else his first name in Telegram), his morning's time,
    the markets switch (None: this instance has no markets), tomorrow's day and the markets' lines of the example.
    None: no setup to show."""
    if not await is_open(ctx):
        return None
    name = await ctx.kv.get("call_name")
    if name is None and ctx.access is not None and ctx.owner.id in ctx.access.users:
        name = " ".join(ctx.access.users[ctx.owner.id].name.split())[:CALL_NAME_MAX].strip()
    on = bool(await ctx.kv.get("markets_on")) if ctx.markets_example is not None else None
    return {"name": name or "", "time": str(await ctx.kv.get("morning_time")), "markets": on,
            "day": fmt_day(ctx.clock.today() + timedelta(days=1)), "block": await _block(ctx)}


async def _block(ctx: AppContext) -> list[str]:
    """The markets' block of the example as lines of text. None: no markets here, or their sources are silent, slow
    or broken — an example is not worth a screen that does not open."""
    if ctx.markets_example is None:
        return []
    try:
        text = await asyncio.wait_for(ctx.markets_example(ctx), WAIT)
    except Exception as exc:  # noqa: BLE001 - a timeout too
        log.warning("the markets example of %s failed (%s)", log_tag(ctx.owner.id), type(exc).__name__)
        return []
    return [unescape(TAG.sub("", line)).strip() for line in (text or "").splitlines() if line.strip()]


async def finish(ctx: AppContext, body: object) -> bool:
    if not await is_open(ctx):
        return False
    if not isinstance(body, dict) or set(body) != {"time", "name", "markets"} \
            or not isinstance(body["time"], str) or not isinstance(body["name"], str):
        raise ValueError(BODY)
    time = time_of_day(body["time"])  # a time of day only, as his /settings takes it
    if time is None:
        raise ValueError(FORMATS["morning_time"])
    name, markets = validate_setting("call_name", body["name"]), body["markets"]
    if not isinstance(markets, bool if ctx.markets_example is not None else type(None)):
        raise ValueError(BODY)
    later = (int(time[:2]) * 60 + int(time[3:]) + 5) % (24 * 60)  # the deadlines right after the morning
    values: dict[str, object] = {"morning_time": time, "deadlines_time": f"{later // 60:02d}:{later % 60:02d}",
                                 "call_name": name}
    if markets is not None:
        values |= {"markets_on": markets, **({"market_morning": True} if markets else {})}
    said = [("call_name", name, f"имя {escape(name, quote=False)}")] if name else []
    said.append(("morning_time", time, f"утро в {time}"))
    if markets:
        said.append(("markets_on", True, MARKETS_SAID))
    async with wizard.lock(ctx):
        if not await is_open(ctx):
            return False
        await save_settings(ctx, values)
        await ctx.kv.set(wizard.LINES, [["", words, "", key, value, key] for key, value, words in said])
        await ctx.kv.set(wizard.WIZARD, wizard.DONE)
    if ctx.access is not None:
        await ctx.access.go_on(ctx)
    return True
