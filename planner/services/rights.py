"""Who may change which setting, in one place: /settings
(bot/handlers_core: the owner any editable key, another person the keys of text/guest_settings), the chat model's list
(chat_actions: SETTINGS_ALLOWED for the owner, PERSON_SETTINGS for another person) and the wording branch of «Да».

Two surfaces: /settings (chat=False) and a chat request with «Да / Нет» (chat=True). Nobody but the owner changes an
owner-only key (max_users, the markets, the gym): another person has his own three, see text/guest_settings.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from planner.packs import guest_setting_keys
from planner.settings import REGISTRY, editable_keys
from planner.text import guest_settings

if TYPE_CHECKING:
    from planner.context import AppContext

# The settings the owner's chat may change: key → what it is, as the model is told
SETTINGS_ALLOWED = {
    "ping_stickers": "пак стикеров к пингам записи (имя пака или off)",
    "praise": "похвала за вычеркнутые пункты (true/false)",
    "praise_sound": "звук после похвалы (true/false)",
    # «включи рынки», the door the markets hint names
    "markets_on": "рынки: курсы валют и крипты в утре, алерт и /markets (true/false)",
    "market_morning": "рынки в утреннем плане (true/false)",
    "market_alert_pct": "порог алерта по акциям в процентах",
    "market_alert_crypto_pct": "порог алерта по крипте в процентах",
    "sport": "футбол в плане (true/false)",
    "sport_ucl": "вся Лига чемпионов, а не только его команды (true/false)",
    "ask_mood": "вопрос «оценка дня» вечером (true/false)",
    "morning_time": "время утреннего плана, ЧЧ:ММ",
    "evening_time": "время вечерней проверки, ЧЧ:ММ",
    "quiet_hours": "тихие часы, например 23:30-08:00",
    "training_time": "время тренировки по умолчанию, ЧЧ:ММ",
    "gym_days": "дни зала, например вт,чт",
    # «будь дерзче», «говори спокойно»
    "tone": "тон ответов: спокойный, свой или дерзкий",
    "tone_swear": "можно ли мат при тоне «свой» или «дерзкий» (true/false)",
}
# Another person's own words the owner's chat has not (his list above is his prompt, word for word): «зови меня Аня»
# is the name in his morning's first line
PERSON_ONLY = {"call_name": "как звать его в первой строке утреннего плана (имя; off — без имени)"}
CHAT_DOCS = {**SETTINGS_ALLOWED, **PERSON_ONLY}


# Another person's chat keys: those of his own /settings (the guest packs' guest_settings) that are in the lists above;
# the rest are the owner's features (markets, football, the gym, praise)
PERSON_CHAT = tuple(k for k in guest_setting_keys() if k in CHAT_DOCS)


def is_person(ctx: AppContext) -> bool:
    """Another person's context, not the owner's: the one place the rule «who is the owner» is read for settings."""
    return not ctx.runs_instance


async def keeps_raw_text(ctx: AppContext) -> bool:
    """His messages keep their text and transcript (the history's search index reads them): the owner's always,
    another person's only with store_raw_text, which he cannot change himself."""
    return not is_person(ctx) or bool(await ctx.kv.get("store_raw_text"))


def visible_keys(ctx: AppContext, *, chat: bool = False) -> list[str]:
    """The keys this context's person may change on that surface, as it lists them."""
    if is_person(ctx):
        return list(PERSON_CHAT if chat else guest_setting_keys())
    return list(SETTINGS_ALLOWED) if chat else editable_keys()


def can_edit(ctx: AppContext, key: str, *, chat: bool = False) -> bool:
    return key in REGISTRY and key in visible_keys(ctx, chat=chat)


def chat_offers_person(key: str) -> bool:
    """A setting the chat model may name for another person (chat_actions.offered asks it before any context)."""
    return key in PERSON_CHAT


def in_his_words(ctx: AppContext, key: str) -> bool:
    """Another person's setting: said in his words (text/guest_settings), a time of day only."""
    return key in guest_settings.DOCS and is_person(ctx)
