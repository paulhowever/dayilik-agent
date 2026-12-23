"""Short news for the people (guests) after a deploy: only when there is something worth their attention.

An announcement is a file <YYYY-MM-DD>[-slug].txt in planner/announcements (the first one makes the folder): a title
line and at most three «• » lines (tests/test_announce.py holds the shape). No new file in a deploy means silence:
fixes and technical changes are never announced to them (the owner has his own line, services/changes.py). Each
person hears each file once, in his «бот» chat, silently and outside his quiet hours; a file older than FRESH is
never sent (a guest who joins later does not get last month's news). The ids sent are kept in his own base (SENT).
With his stickers on, one sticker follows the news.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING

from aiogram.exceptions import TelegramAPIError

from planner.settings import STATE

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

FOLDER = Path(__file__).resolve().parent.parent / "announcements"
NAME = re.compile(r"(\d{4}-\d{2}-\d{2})(?:-[a-z0-9-]+)?")
SENT = f"{STATE}announce:sent"  # his base: the announcement ids he was told (or that could never reach him)
FRESH = timedelta(days=7)  # a deploy stuck for days still brings its news; a month-old one stays untold
MAX_POINTS = 3


@dataclass(frozen=True)
class Announcement:
    id: str
    day: date
    title: str
    points: tuple[str, ...]

    def render(self) -> str:
        return "\n".join([f"<b>{escape(self.title, quote=False)}</b>",
                          *(f"• {escape(p, quote=False)}" for p in self.points)])


def parse(name: str, text: str) -> Announcement:
    """One file; ValueError on a wrong name or shape (the test over the folder catches it before a deploy)."""
    m = NAME.fullmatch(name)
    if m is None:
        raise ValueError(f"{name}: not <YYYY-MM-DD>[-slug]")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or lines[0].startswith("•"):
        raise ValueError(f"{name}: no title line")
    points = tuple(line[1:].strip() for line in lines[1:])
    if any(not line.startswith("•") for line in lines[1:]) or not 1 <= len(points) <= MAX_POINTS:
        raise ValueError(f"{name}: 1..{MAX_POINTS} lines «• …» after the title")
    return Announcement(name, date.fromisoformat(m.group(1)), lines[0], points)


def load(folder: Path = FOLDER) -> list[Announcement]:
    """Every announcement in the folder, oldest first; a broken file is logged and skipped, never sent."""
    out: list[Announcement] = []
    for path in sorted(folder.glob("*.txt")):
        try:
            out.append(parse(path.stem, path.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            log.warning("announce: %s skipped: %s", path.name, exc)
    return out


async def tell_people(main: AppContext) -> int:
    """Each fresh announcement (dated today or up to FRESH ago) to each guest not told yet. Returns how many
    messages went out."""
    if main.tenants is None:
        return 0
    today = main.clock.today()
    fresh = [a for a in load(FOLDER) if timedelta(0) <= today - a.day <= FRESH]
    if not fresh:
        return 0
    told = 0
    for ctx in main.tenants.contexts():
        if ctx is main:
            continue  # the owner reads his own deploy line
        told += await _tell(ctx, fresh)
    return told


async def _tell(ctx: AppContext, fresh: list[Announcement]) -> int:
    sent = await ctx.kv.get(SENT)
    seen = list(sent) if isinstance(sent, list) else []
    told = 0
    for a in fresh:
        if a.id in seen:
            continue
        try:
            msg_id = await ctx.notifier.send_silent("announce", a.render(), topic="bot")
        except TelegramAPIError as exc:  # blocked the bot, chat gone: not asked again every 5 minutes
            log.warning("announce %s: refused (%s)", a.id, type(exc).__name__)
            msg_id = 0
        except Exception as exc:  # noqa: BLE001 - a network error: the next run tries again
            log.warning("announce %s: not sent (%s)", a.id, type(exc).__name__)
            continue
        if msg_id is None:
            return told  # his quiet hours: the rest wait with it
        seen.append(a.id)
        await ctx.kv.set(SENT, seen)
        told += bool(msg_id)
        if msg_id:
            await _sticker(ctx)
    return told


async def _sticker(ctx: AppContext) -> None:
    """One sticker under the news when he has the memes on (praise_sticker or morning_sticker, his own
    switches). A bonus: stickers.send_random logs and swallows any failure."""
    from planner.services import stickers

    if await ctx.kv.get("praise_sticker") or await ctx.kv.get("morning_sticker"):
        await stickers.send_random(ctx, thread_id=await ctx.bot_thread(), pack=stickers.GUEST_PACK)
