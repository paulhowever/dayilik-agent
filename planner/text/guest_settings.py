"""Another person's settings in his own words: his /settings (bot/handlers_core) and a chat request with
«Да» (services/chat_actions) say «Утро теперь в 08:30.», never «morning_time = "08:30"». His times are a time of day
only: «sun 18:00» or «mon,thu 09:00» (the owner's weekly forms) would turn his morning into a weekly one.

The deadlines have a time of their own (the job proactive.deadlines): moving the morning does not move them.
"""

from __future__ import annotations

import re
from typing import Any

from planner.text.schedule import parse_classes

# key → what it is, as his /settings lists it
DOCS = {"morning_time": "утренний план",
        "deadlines_time": "напоминания о сроках, в своё время: утро его не сдвигает",
        "monthly_time": "итог месяца 1-го числа: картинка закрытого за месяц",
        "quiet_hours": "тихие часы: в них бот молчит, сообщения придут после",
        "hints": "подсказки о возможностях: строка под квитанцией или ответом, не чаще раза в день",
        "morning_sticker": "стикер после утреннего плана (on или off)",
        "praise_sticker": "стикер, когда закрываешь дело, до трёх в день (on или off)",
        # the level of a deed: a high deadline's days and the kinds high without a word
        "important_offsets": "за сколько дней до срока напоминать о важном деле",
        "important_kinds": "дела, важные без слова: экзамен, зачёт, защита, кр, собес",
        "call_name": "как тебя звать в первой строке утра; off — без имени",
        # the daily phrase: his own switch and themes, the built-in set
        "phrase_on": "фраза дня последним блоком утра, под дела дня (on или off)",
        "phrase_themes": "темы фразы дня: уверенность, ошибки, старт, фокус, спокойствие, отдых; off — все",
        # his plan message: the bot pins it once, and its window in his private chat
        "bot_pins": "сообщение плана: бот закрепляет его сам; off — открепит, а в личке уберёт",
        "plan_pin_days": "сколько дней в сообщении плана в личке, от 1 до 7",
        # the study feature's key, the same list as /hide and /unhide
        "study_hide": "пары с этими словами не показывать, как /hide; off — показывать все",
        # the schedule feature's key: his own weekly classes, added from a photo
        "classes": "постоянные пары, из фото расписания; off — убрать все",
        # the money pack: his switch, then his own lists and thresholds over the shared poll
        "markets_on": "рынки: котировки в утре, алерт о сильных движениях и /markets",
        "market_morning": "рынки в утреннем плане",
        "market_crypto": "монеты CoinGecko через запятую",
        "market_currencies": "валюты ЦБ через запятую",
        "market_shares": "акции Мосбиржи через запятую",
        "market_alert_pct": "порог алерта по акциям, %",
        "market_alert_crypto_pct": "порог алерта по крипте, %",
        # the sport pack: his switch, then the whole Champions League and his own teams (ESPN ids)
        "sport": "футбол в плане: матчи твоих команд, без пингов",
        "sport_ucl": "вся Лига чемпионов, а не только твои команды",
        "sport_teams": "твои команды: Арсенал, Севилья — найду их сам; off — убрать все",
        # the bot's tone
        "tone": "как я пишу: спокойный, свой или дерзкий; факты и даты те же",
        "tone_swear": "мат при тоне «свой» или «дерзкий» (on или off)"}
EXAMPLES = {"morning_time": "09:00", "deadlines_time": "09:05", "monthly_time": "10:00",
            "quiet_hours": "00:00-08:00", "hints": "off",
            "morning_sticker": "on", "praise_sticker": "on",
            "important_offsets": "14,7,3,1,0", "important_kinds": "экзамен,собес",
            "call_name": "Аня", "phrase_on": "on", "phrase_themes": "фокус,старт", "bot_pins": "off",
            "plan_pin_days": "5",
            "study_hide": "английский физра", "classes": "off", "markets_on": "on",
            "market_morning": "off",
            "market_crypto": "bitcoin,ethereum", "market_currencies": "USD,CNY", "market_shares": "TEST1,TEST2",
            "market_alert_pct": "5", "market_alert_crypto_pct": "8", "sport": "on", "sport_ucl": "off",
            "sport_teams": "Севилья,Арсенал", "tone": "свой", "tone_swear": "off"}
FORMATS = {"morning_time": "время в формате 08:30", "deadlines_time": "время в формате 08:30",
           "monthly_time": "время в формате 08:30",
           "quiet_hours": "тихие часы в формате 23:30-08:00", "hints": "on или off", "morning_sticker": "on или off",
           "praise_sticker": "on или off",
           "important_offsets": "дни через запятую, например 14,7,3,1,0",
           "important_kinds": "слова из списка: экзамен, зачёт, защита, кр, собес; off — ни одно",
           "call_name": "имя до 30 символов; off — без имени", "phrase_on": "on или off",
           "phrase_themes": "темы через запятую: уверенность, ошибки, старт, фокус, спокойствие, отдых",
           "bot_pins": "on или off", "plan_pin_days": "число дней от 1 до 7",
           "study_hide": "слова через пробел, например физра",
           "classes": "off — убрать все; добавить — кинь фото расписания",
           "markets_on": "on или off", "market_morning": "on или off",
           "market_crypto": "монеты через запятую, например bitcoin,ethereum",
           "market_currencies": "коды валют через запятую, например USD,CNY",
           "market_shares": "тикеры через запятую", "market_alert_pct": "число процентов, например 5",
           "market_alert_crypto_pct": "число процентов, например 8", "sport": "on или off", "sport_ucl": "on или off",
           "sport_teams": "команды через запятую: Севилья, Арсенал (или с id на espn.com: Арсенал:101)",
           "tone": "спокойный, свой или дерзкий", "tone_swear": "on или off"}
# key → (its name at the start of a sentence, the word before its value)
_NAMES = {"morning_time": ("Утро", "в "), "deadlines_time": ("Напоминания о сроках", "в "),
          "monthly_time": ("Итог месяца", "в "),
          "quiet_hours": ("Тихие часы", ""), "hints": ("Подсказки", ""), "morning_sticker": ("Стикер к утру", ""),
          "praise_sticker": ("Стикер за сделанное", ""),
          "important_offsets": ("Дни напоминаний о важном", ""), "important_kinds": ("Важные сами", ""),
          "call_name": ("Зову тебя", ""), "phrase_on": ("Фраза дня", ""), "phrase_themes": ("Темы фразы", ""),
          "bot_pins": ("Закреп плана", ""), "plan_pin_days": ("Дней в плане", ""),
          "study_hide": ("Скрытые слова", ""), "classes": ("Постоянные пары", ""),
          "markets_on": ("Рынки", ""),
          "market_morning": ("Рынки в утре", ""), "market_crypto": ("Монеты", ""),
          "market_currencies": ("Валюты", ""), "market_shares": ("Акции", ""),
          "market_alert_pct": ("Порог по акциям", ""), "market_alert_crypto_pct": ("Порог по крипте", ""),
          "sport": ("Футбол", ""), "sport_ucl": ("Вся Лига чемпионов", ""), "sport_teams": ("Команды", ""),
          "tone": ("Тон", ""), "tone_swear": ("Мат", "")}
# key → the flag of his own base the key needs before his /settings and Mini App list it: study_hide once he joined the
# group's study layer (features/study JOINED; after his «Нет» there is not a word about study); his market lists and
# thresholds once he turned the markets on
NEEDS = {"study_hide": "study_group", "classes": "classes",  # his classes: once he has some
         **dict.fromkeys(("market_morning", "market_crypto", "market_currencies", "market_shares", "market_alert_pct",
                          "market_alert_crypto_pct"), "markets_on"),
         **dict.fromkeys(("sport_ucl", "sport_teams"), "sport")}  # his football's keys once he turned it on
_HHMM_RE = re.compile(r"(\d{1,2}):(\d{2})", re.ASCII)  # «٠٩:٠٠» is no time: int() would half-convert it
TIMES = ("morning_time", "deadlines_time", "monthly_time")
NO_NAME = "без имени"  # call_name is the one key of his that may be blank


def time_of_day(raw: str) -> str | None:
    """«8:30» → «08:30»; None for anything that is no time of day."""
    m = _HHMM_RE.fullmatch(raw.strip())
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        return None
    return f"{int(m[1]):02d}:{m[2]}"


async def open_keys(kv: Any, keys: list[str]) -> list[str]:
    """Those of his keys his own base opens (NEEDS): kv is his ctx.kv."""
    return [k for k in keys if k not in NEEDS or await kv.get(NEEDS[k])]


def shown(value: object) -> str:
    """His value as he reads it: a list as «английский, физра» (none: «нет»), a switch as «вкл» / «выкл», a threshold
    as «2,5», no name as «без имени», anything else as it is."""
    if isinstance(value, bool):
        return "вкл" if value else "выкл"
    if value is None or value == "":
        return NO_NAME
    if isinstance(value, float):  # a threshold: «3», «2,5»
        return f"{value:g}".replace(".", ",")
    if isinstance(value, list) and value and all(isinstance(v, dict) and ("id" in v or set(v) == {"name"})
                                                 for v in value):  # sport_teams; a name not looked up yet has no id
        return ", ".join(f"{v.get('name')}:{v['id']}" if "id" in v else str(v["name"]) for v in value)
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):  # classes, as /classes
        return "; ".join(slot.label() for slot in parse_classes(value)) or "нет"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value) or "нет"
    return str(value)


def _said(key: str, value: str) -> tuple[str, str]:
    name, before = _NAMES[key]
    return name, f"{before}{value or NO_NAME}"


def _sentence(name: str, rest: str, inline: bool) -> str:
    """«Утро теперь в 08:30.»; inline: «утро теперь в 08:30», a line under «Да» as the other actions' lines are."""
    return f"{name[0].lower()}{name[1:]} {rest}" if inline else f"{name} {rest}."


def changed(key: str, value: str, *, inline: bool = False) -> str:
    """«Утро теперь в 08:30.», «Тихие часы теперь 00:00-09:00.»"""
    name, value = _said(key, value)
    return _sentence(name, f"теперь {value}", inline)


def unchanged(key: str, value: str, *, inline: bool = False) -> str:
    """«Утро и так в 08:30.»: nothing was changed, nothing is claimed."""
    name, value = _said(key, value)
    return _sentence(name, f"и так {value}", inline)


def asked(key: str, value: str) -> str:
    """«утро — в 08:30»: what «Да» would change."""
    name, value = _said(key, value)
    return f"{name[0].lower()}{name[1:]} — {value}"
