"""How a study item reads outside its feature: the date as the groupmates and the board see it, the page of the
work, a my.itmo lesson and its online link. Neutral ground, so board, group, homework, myitmo and the core do not
import each other."""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from planner.models import ItemType
from planner.text.dates import WEEKDAY_SHORT, fmt_day

if TYPE_CHECKING:
    from planner.clock import Clock
    from planner.models import Item


def when(clock: Clock, item: Item) -> str:
    """«до сб, 24 окт» for a deadline, «сб, 24 окт, 15:00» for a timed one, '' without a date."""
    if item.start_at is None:
        return ""
    day = fmt_day(clock.local(item.start_at), clock.today())
    if item.type == ItemType.DEADLINE:
        return f"до {day}"
    return day if item.all_day else f"{day}, {clock.local(item.start_at):%H:%M}"


def work_url(item: Item) -> str | None:
    """The work's page on its course site: meta.url of an item read from there (homework), meta.hw.url of the
    owner's line glued to one."""
    url = item.meta.get("url") or (item.meta.get("hw") or {}).get("url")
    return url if isinstance(url, str) and url.startswith(("https://", "http://")) else None


# --- my.itmo lessons (the myitmo feature makes them) -------------------------------------------------------------

MYITMO_SOURCE = "myitmo:"  # meta.source of a lesson: «myitmo:<pair_id>:<date>»
WEEKDAYS = {name: i for i, name in enumerate(WEEKDAY_SHORT)}


def is_myitmo(item: Item) -> bool:
    return str(item.meta.get("source") or "").startswith(MYITMO_SOURCE)


def hidden_by(item: Item, rules: list[str], tz: Any) -> str | None:
    """The owner's rule that hides this lesson: every word must be in the title, a weekday word (сб) must match
    the day. «чт python лаба» hides the Thursday Python labs and keeps the lecture."""
    title = item.title.lower()
    day = item.start_at.astimezone(tz).weekday() if item.start_at else None
    for rule in rules:
        words = str(rule).lower().split()
        days = {WEEKDAYS[w] for w in words if w in WEEKDAYS}
        rest = [w for w in words if w not in WEEKDAYS]
        if rest and all(w in title for w in rest) and (not days or day in days):
            return str(rule)
    return None


LINK_SITES = {"zoom.us": "Zoom", "ktalk.ru": "Контур Толк"}


def link_label(url: str) -> str:
    """«Zoom», «Контур Толк» by the link's site, «ссылка» for any other."""
    host = urlsplit(url).hostname or ""
    return next((name for site, name in LINK_SITES.items() if host == site or host.endswith(f".{site}")), "ссылка")


def class_link(title: str, links: dict[str, str]) -> str | None:
    """The owner's link for a class (settings class_links): by its title «Общее языкознание (лекция)», else by the
    subject alone, which covers every kind of it. Case and spaces do not matter."""
    def key(text: str) -> str:
        return " ".join(text.lower().split())

    own = {key(k): v for k, v in links.items()}
    return own.get(key(title)) or own.get(key(title.rsplit(" (", 1)[0]))  # only the last «(вид)» is the kind


def link_html(item: Item) -> str:
    """The online class link (meta.link), named by its site, with its password."""
    url = str(item.meta["link"])
    text = f'<a href="{escape(url, quote=True)}">{link_label(url)}</a>'
    if item.meta.get("link_password"):
        text += f" (пароль <code>{escape(str(item.meta['link_password']))}</code>)"
    return text
