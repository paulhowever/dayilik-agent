
from __future__ import annotations

from dataclasses import dataclass
from html import escape
from typing import TYPE_CHECKING, Any

from planner.services import chat_actions, rights
from planner.services.chat_actions.base import Proposed
from planner.services.chat_actions.memory import class_key, class_titles
from planner.text.ru import clip

if TYPE_CHECKING:
    from aiogram.types import InlineKeyboardMarkup

    from planner.context import AppContext

MAX_LINES = 12  # one message, a screen of lines at most
MAX_CLASSES = 30

_LINK = {"type": "object", "properties": {"class": {"type": "string"}, "url": {"type": "string"}},
         "required": ["class", "url"], "additionalProperties": False}
STUDY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"links": {"type": "array", "items": _LINK}},
    "required": ["links"],
    "additionalProperties": False,
}

PROMPT = """- study: только для учебного файла (расписание, скрин чата или канала со ссылками на онлайн-пары, \
страница курса), иначе пустые списки. links — ссылки на онлайн-пары (zoom, ktalk, teams, meet…): class — \
…"""


@dataclass(frozen=True)
class Offer:
    text: str
    kb: InlineKeyboardMarkup | None  # None: only notes, nothing to say «Да» to


async def prompt_lines(ctx: AppContext) -> list[str]:
    titles = sorted(await class_titles(ctx))[:MAX_CLASSES]
    return ["", "Пары: " + "; ".join(titles)] if titles else []


async def proposals(ctx: AppContext, study: Any) -> tuple[list[Proposed], list[str]]:
    """The actions the file's study block asks for and the lines about what was not taken."""
    if not isinstance(study, dict):
        return [], []
    found: list[Proposed] = []
    notes: list[str] = []
    if rights.can_edit(ctx, "class_links"):
        titles = await class_titles(ctx)
        links = dict(await ctx.kv.get("class_links") or {})
        for raw in list(study.get("links") or [])[:MAX_LINES]:
            if not isinstance(raw, dict):
                continue
            name, url = str(raw.get("class") or "").strip(), str(raw.get("url") or "").strip()
            if not url.startswith(("https://", "http://")) or " " in url or not name:
                continue
            key = name if name in titles else class_key(titles, name)
            if key is None:
                notes.append(f"не нашёл пару «{escape(clip(name, 60))}» в расписании — ссылку не взял")
            elif links.get(key) != url and all(p.arg.partition(" ")[2] != key for p in found):
                found.append(Proposed("class_link", f"{url} {key}"))
    return found[:MAX_LINES], notes


async def offer(ctx: AppContext, study: Any) -> Offer | None:
    """One message with every line and one «Да / Нет»; None when the file asks for nothing new."""
    found, notes = await proposals(ctx, study)
    if not found and not notes:
        return None
    if not found:
        return Offer("\n".join(f"<i>{n}</i>" for n in notes), None)
    bundle = chat_actions.bundle(found)
    lines = ["<b>Из файла в настройки учёбы:</b>", chat_actions.describe(bundle),
             *(f"<i>{n}</i>" for n in notes), "<b>Добавить?</b>"]
    return Offer("\n".join(lines), await chat_actions.propose(ctx, bundle))
