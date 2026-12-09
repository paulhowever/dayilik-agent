"""A random sticker from a public pack after a ping (setting ping_stickers = pack name, e.g. «hotcherry» from
t.me/addstickers/hotcherry). Any bot may read a public sticker set and send its stickers by file id; the list
is fetched once a day. A sticker is a bonus: any failure is logged and the ping stays as it is.
"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

REFRESH = timedelta(hours=24)
OFF = ("", "off", "no", "нет", "выкл")


async def _ids(ctx: AppContext, name: str) -> list[str]:
    cache: dict[str, tuple[datetime, list[str]]] = ctx.extras.setdefault("stickers", {})
    cached = cache.get(name)
    if cached and ctx.clock.now() - cached[0] < REFRESH:
        return cached[1]
    ids = await ctx.tg.sticker_set(name)
    cache[name] = (ctx.clock.now(), ids)
    return ids


GUEST_PACK = "hotcherry"  # what a guest's switch `morning_sticker` means


async def send_random(ctx: AppContext, *, chat_id: int | None = None, thread_id: int | None = None,
                      morning: bool = False, pack: str | None = None) -> int | None:
    """pack: this pack, not ping_stickers (a closed deed's sticker is always hotcherry: the caller read the switch)."""
    name = pack or str(await ctx.kv.get("ping_stickers") or "").strip().removeprefix("https://t.me/addstickers/")
    if not name and morning and await ctx.kv.get("morning_sticker"):  # a person's own switch, only for the morning
        name = GUEST_PACK
    if name.lower() in OFF:
        return None
    try:
        ids = await _ids(ctx, name)
        if not ids:
            return None
        last = ctx.extras.get("sticker_last")
        file_id = random.choice([i for i in ids if i != last] or ids)
        ctx.extras["sticker_last"] = file_id
        return await ctx.tg.send_sticker(file_id, chat_id=chat_id, thread_id=thread_id)
    except Exception as exc:  # noqa: BLE001 - a missing pack or a Telegram hiccup never breaks the ping
        log.warning("sticker from %s not sent: %s", name, type(exc).__name__)
        return None
