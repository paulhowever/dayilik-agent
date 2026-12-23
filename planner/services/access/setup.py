"""«Твоё утро»: the Mini App's one screen after «Согласен» in the
app, in place of the questions. `view` is what it shows and writes nothing; `finish` is its «Готово» — the time, the
deadlines five minutes later, the name and the markets switch as one journal group (one /undo takes them back), and
the setup is over: the chat gets the welcome again, with `summary` (decisions.go_on). «Согласен» in the chat has no
setup at all (`in_chat`): the defaults and his name from Telegram. The chat asks nothing."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import timedelta
from html import escape, unescape
from typing import TYPE_CHECKING, Any

from planner.services.access import entry, wizard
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


GONE = "Настройка теперь в daylik"  # the popup under an old wizard's button («wiz:»)
TUNED = "app"  # wizard.ASKED: the welcome with «Настроить утро» is on his screen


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
    if name is None:
        name = telegram_name(ctx)
    on = bool(await ctx.kv.get("markets_on")) if ctx.markets_example is not None else None
    return {"name": name or "", "time": str(await ctx.kv.get("morning_time")), "markets": on,
            "day": fmt_day(ctx.clock.today() + timedelta(days=1)), "block": await _block(ctx)}


def telegram_name(ctx: AppContext) -> str:
    """His first name in Telegram as a call_name may be: cut, one line, nothing invisible; blank when unknown."""
    user = ctx.access.users.get(ctx.owner.id) if ctx.access is not None and ctx.owner.id is not None else None
    raw = " ".join((user.name if user is not None else "").split())[:CALL_NAME_MAX]
    return validate_setting("call_name", raw)


async def line(ctx: AppContext) -> int | None:
    """The id of his welcome while it carries «Настроить утро» (a live message of the way in: the menu job moves its
    button to a new address); None once the setup is over or before the welcome went out."""
    if await ctx.kv.get(wizard.WIZARD) != wizard.BEGIN or await ctx.kv.get(wizard.ASKED) != TUNED:
        return None
    return (await ctx.kv.get(entry.ENTRY) or {}).get("welcome")


async def begin(ctx: AppContext) -> None:
    """«Согласен» in the app: the setup is open until its «Готово»."""
    await ctx.kv.set(wizard.WIZARD, wizard.BEGIN)


async def in_chat(ctx: AppContext) -> None:
    """«Согласен» in the chat: nothing to set up — the defaults (the morning at 10:00), his name from Telegram unless
    he has one; the setup is over at once."""
    if await ctx.kv.get("call_name") is None:
        await ctx.kv.set("call_name", telegram_name(ctx))
    await ctx.kv.set(wizard.WIZARD, wizard.DONE)


async def summary(ctx: AppContext) -> str:
    """«Настроил: имя Аня · утро в 08:00 · курс доллара и крипты.» — from what his base holds now, not from answers."""
    name = await ctx.kv.get("call_name")
    said = [f"имя {escape(name, quote=False)}"] if name else []
    said.append(f"утро в {await ctx.kv.get('morning_time')}")
    if await ctx.kv.get("markets_on"):
        said.append(MARKETS_SAID)
    return f"Настроил: {' · '.join(said)}."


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
    """«Готово»: {"time", "name", "markets"} written at once and the setup ended. False: there is none to end (a
    second tap); ValueError with the reason: not the screen's body, and nothing is written."""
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
    async with wizard.lock(ctx):
        if not await is_open(ctx):
            return False
        await save_settings(ctx, values)
        await ctx.kv.set(wizard.WIZARD, wizard.DONE)
    if ctx.access is not None:
        await ctx.access.go_on(ctx)  # the welcome again, with the summary; his first morning if he has a deed
    return True
