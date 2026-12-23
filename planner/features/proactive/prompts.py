"""Messages with per-item buttons: render, send (and remember), re-render after an answer."""

from __future__ import annotations

import logging
from datetime import date
from typing import TYPE_CHECKING

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from planner.features.proactive import store
from planner.features.proactive.common import Target, deliver
from planner.features.proactive.store import Offer, Prompt

if TYPE_CHECKING:
    from planner.context import AppContext

log = logging.getLogger(__name__)

# The p:<action>:... callbacks an item button may carry; buttons.press() accepts exactly these.
ITEM_ACTIONS = ("done", "tmr", "drop", "snz", "rdone", "rskip")

# Lines of a kind that tell an answer in their own words (an AI-radar article: «прочитал», not «сделано»)
ANSWER_NOTES = {"article": {"done": "✔️ прочитал", "drop": "✖️ мимо"}}
SPACED = ("ai_radar",)  # prompts whose lines are blocks of several lines: a blank line between them

MAX_OFFERS = 20  # Telegram allows 100 buttons per message; 3 per item plus the mood row
STUCK_TITLE = "<b>Висит второй день, что делаем?</b>"
MOOD_QUESTION = "Как прошёл день? Оценка от 1 до 5, можно пропустить."


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _data(action: str, *args: object) -> str:
    assert action in ITEM_ACTIONS, action
    return ":".join(["p", action, *map(str, args)])


def offer_buttons(offer: Offer, prefix: str = "", day: date | None = None) -> list[InlineKeyboardButton]:
    iid = offer.item_id
    on = f":{day:%Y%m%d}" if day else ""
    if offer.kind == "routine":  # one day of a series: done or skipped, the series stays
        spec = [("Сделано", _data("rdone", f"{iid}{on}")), ("Пропустить", _data("rskip", f"{iid}{on}"))]
    elif offer.kind == "article":  # an AI-radar article in his plan
        spec = [("Прочитал", _data("done", iid)), ("Мимо", _data("drop", iid))]
    elif offer.kind == "check":  # the owner's plan is the truth: only mark done, never move or drop
        spec = [("Сделано", _data("done", iid))]
    elif offer.kind == "deadline":
        spec = [("Сделано", _data("done", iid)), ("Завтра", _data("snz", iid, 1)), ("+3 дн", _data("snz", iid, 3))]
    else:
        spec = [("Сделано", _data("done", iid)), ("На завтра", _data("tmr", iid)), ("Снять", _data("drop", iid))]
    return [_btn(prefix + text, data) for text, data in spec]


def mood_row(day: date | None = None) -> list[InlineKeyboardButton]:
    on = f":{day:%Y%m%d}" if day else ""
    return [_btn(str(n), f"p:mood:{n}{on}") for n in range(1, 6)]


def render(prompt: Prompt) -> tuple[str, InlineKeyboardMarkup | None]:
    """Answered lines get their outcome appended and lose their buttons."""
    numbered = len(prompt.offers) > 1
    lines = [prompt.header]
    rows: list[list[InlineKeyboardButton]] = []
    main = [o for o in prompt.offers if o.kind != "stuck"]
    stuck = [o for o in prompt.offers if o.kind == "stuck"]
    n = 0
    for group, title in ((main, None), (stuck, STUCK_TITLE)):
        if not group:
            continue
        if title:
            lines += ["", title]
        for offer in group:
            n += 1
            text = (f"{n}. " if numbered else "• ") + offer.line
            if offer.answer:
                text += f" — {ANSWER_NOTES.get(offer.kind, {}).get(offer.answer) or offer.note or 'ок'}"
            else:
                rows.append(offer_buttons(offer, f"{n}: " if numbered else "", prompt.day))
            lines += ["", text] if prompt.kind in SPACED else [text]
    if prompt.footer:
        lines.append(prompt.footer)
    if prompt.mood is not None:
        lines += ["", MOOD_QUESTION if prompt.mood == 0 else f"Оценка дня: {prompt.mood}"]
        if prompt.mood == 0:
            rows.append(mood_row(prompt.day))
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def cap(prompt: Prompt) -> Prompt:
    """Keep at most MAX_OFFERS lines with buttons; the rest is counted in the footer."""
    extra = len(prompt.offers) - MAX_OFFERS
    if extra > 0:
        prompt.offers = prompt.offers[:MAX_OFFERS]
        prompt.footer = (prompt.footer + "\n" if prompt.footer else "") + f"…и ещё {extra}"
    return prompt


async def send_prompt(ctx: AppContext, prompt: Prompt, target: Target | None = None) -> int | None:
    text, kb = render(cap(prompt))
    sent = await deliver(ctx, prompt.kind, text, kb, target)
    if sent is None:
        return None
    chat_id, msg_id = sent
    await store.save_prompt(ctx.db, chat_id, msg_id, prompt, ctx.clock.now())
    return msg_id


async def refresh_prompt(ctx: AppContext, chat_id: int, msg_id: int) -> None:
    prompt = await store.load_prompt(ctx.db, chat_id, msg_id)
    if prompt is None:
        return
    text, kb = render(prompt)
    try:
        await ctx.tg.edit(msg_id, text, kb=kb, chat_id=chat_id)
    except Exception as exc:  # noqa: BLE001 - too old to edit, deleted by the owner, ...
        log.warning("could not update proactive message %s: %s", msg_id, type(exc).__name__)
