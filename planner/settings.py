"""Runtime settings: one registry of every key the bot reads, its default, its rule and whether /settings shows it.

Core keys are registered here, a feature adds its own with Feature.settings() (registered when the context is
built). Keys a feature uses that the core also reads or checks keep a core fallback here (default and rule): the
feature declares them with its doc text (documented()), and without the feature they still validate.
What the bot keeps for itself (the last praise, a daily notice marker, a job's failure) is not a setting: it lives
under the «state:» prefix, which /settings never shows and the registry does not list.
"""

from __future__ import annotations

import copy
import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from planner.text.coins import CRYPTO_TICKERS, TICKER_TO_COIN
from planner.text.dates import WEEKDAY_KEYS, WEEKDAY_SHORT
from planner.text import tone
from planner.text.schedule import parse_classes, parse_schedule
from planner.topics import ALWAYS_QUIET, HARD_QUIET, IGNORED_ROLES, KNOWN_ROLES, UNREAD_ROLES, topic_role

log = logging.getLogger(__name__)

STATE = "state:"  # prefix of the bot's own bookkeeping keys


@dataclass(frozen=True)
class SettingSpec:
    key: str
    default: Any
    parse: Callable[..., Any] | None = None  # None: no rule, so /settings cannot change it
    editable: bool = True  # False: kept by the bot or another command (/watch, /memory), hidden from /settings
    doc: str = ""
    # Form meta for the Mini App
    title: str = ""  # a label; blank: the first part of doc, else the key
    kind: str = ""  # one of KINDS; blank: kind_of() works it out from the default and the rule
    screen: str = ""  # a screen of its own («time», «study», «sport», «money»); blank: only «all settings»
    row: str = ""  # a `rows` key's record: text (a string), link («пара → URL» of an object), team («Имя: id»)
    group: str = ""  # the feature's title, the core's «Основное»; set by register()

    def __post_init__(self) -> None:
        if not self.title:
            first = re.split(r"\s+[—–-]\s+|:\s|;|\s\(", self.doc, maxsplit=1)[0].strip()
            object.__setattr__(self, "title", first or self.key)


# Runtime settings editable with /settings. Times are MSK.
# Neutral values for anyone's instance; one's own live in the owner's pack and fill his base once
# (the owner's pack).
DEFAULT_SETTINGS: dict[str, Any] = {
    "morning_time": "10:00",
    "deadlines_time": "10:05",  # right after the morning plan
    "evening_time": "22:00",
    "weekly_time": "sun 18:00",
    "monthly_time": "12:00",
    "mail_time": "mon,thu 10:30",
    "mail_watch": True,  # every 15 minutes: job letters and interviews come at once as a ping, not in the digest
    "rhythm_question_time": "20:00",
    "rhythm": False,  # rhythm's own questions and Sunday portrait (/rhythm and /import still answer)
    "quiet_hours": "23:30-08:00",
    "push_limit": 6,
    "itmo_day": None,
    "ask_mood": True,
    # Evening = a check of the owner's plan: classes/trainings as «было», tasks with «Сделано» only,
    # nothing moved by the bot, «Не забыли?» for bot-known events missing from the plan. Off: full review.
    "evening_check": True,
    "glossary_msg_id": None,
    "gym_days": [],
    "gym_goal_date": None,
    "training_time": "19:00",  # trainings without a time
    "deadline_offsets": [7, 3, 1, 0],
    # A high deed's deadline days and the kinds high by themselves
    "important_offsets": [14, 7, 3, 2, 1, 0],
    "important_kinds": ["экзамен", "зачёт", "защита", "кр", "собес"],
    # The one exception to «no reminders for undated»: his high deeds without a date as
    # one line of the Sunday summary. Off by default: ordinary and low undated deeds are never in it either way
    "important_undated_weekly": False,
    # The bot's tone in the model's texts: calm is the prompt as it was;
    # swearing only with «свой» or «дерзкий», off by default
    "tone": "спокойный",
    "tone_swear": False,
    "lab_day": None,  # the day labs are done (else the ITMO day); Rhythm may change it
    # Items are tracked silently, the bot only reacts 👌 to the message; /what (reply) shows what it understood.
    "classes_question_time": "sun 17:30",
    # Fixed classes. every: "week" = weekly recurring event; "irregular" = every 2-3 weeks, asked on Sunday.
    "classes": [],
    "weekly_rhythm_time": "sun 18:30",
    # The bot never posts into these topics; its messages go to the bot topic (role bot, else General).
    "quiet_topics": ["summary", "itmo", "it", "work", "me", "gym", "docs"],
    "bot_topic": "bot",
    # Markets (numbers only): CoinGecko coin ids, Bank of Russia currency codes, MOEX TQBR tickers. markets_on: the
    # person's switch, off until he turns it on: no morning section, alert or /markets
    "markets_on": False,
    "market_morning": True,
    "market_crypto": ["bitcoin", "ethereum"],
    "market_currencies": ["USD"],
    "market_shares": [],
    "market_alert_pct": 5,
    "market_alert_crypto_pct": 8,
    # Football: the Champions League plus one's own teams (ESPN team ids), dates only, no pings; off until he turns it
    # on (a plan has no matches nobody asked for)
    "sport": False,
    "myitmo_hide": [],  # my.itmo lessons not to show, e.g. «чт python лаба» (all words in the title, weekday)
    # The owner's link for a class, over the one my.itmo gives: «Общее языкознание (лекция)» (or the subject alone,
    # for every kind) → URL; «запомни» with a link and a class proposes one
    "class_links": {},
    "ping_stickers": "",  # a public sticker pack: after the morning brief, the monthly digest, sign-up pings
    "sport_ucl": False,
    "sport_teams": [],
    "sport_days": 14,
    "sport_time": "06:00",
    # iCloud «Занятость»: «Занят» blocks for classes, the focus block, trainings and interviews (no titles)
    "busy_calendar": True,
    # History questions in «бот» and /q: the topics whose messages and items are searched (docs never) and the
    # daily tokens of the second, answering model call
    "history_topics": ["summary", "itmo", "gym", "work", "it"],
    "history_daily_tokens": 40000,
    # The vault tool (the owner's Obsidian pages from his Mac): daily tokens of its second, answering model call
    "vault_daily_tokens": 60000,
    # News written to «бот» (and his private chat) goes into the plan with a receipt and «Не то»; off: the chat
    # only answers
    "asks_capture": True,
    # Closed days, weeks and months as markdown in data/vault_out, pulled by the owner's Mac into his vault
    "vault_out": False,
    # People who use the planner, the owner included: «Пустить» needs a free place
    "max_users": 5,
    # A guest's tokens per day (the owner's and the guests' shared ceiling is this × max_users)
    "guest_daily_tokens": 40000,
    # ...and per month (a big day would run the default million out in days)
    "guest_monthly_tokens": 1_000_000,
    # The open entry: the switch, off — entry by
    # application; the consents a day it takes; a guest's messages and files a day, in both modes
    "access_open": False,
    "open_daily_joins": 3,
    "guest_daily_messages": 150,
    "guest_daily_files": 10,
    # Where the plan is: board — the bot's posts in summary and itmo, his messages
    # in itmo are input as in «бот», summary he only reads; pin — his pinned messages, read line by line
    "plan_source": "board",
    # The instance owner's name in the texts other people get («Аня посмотрит заявку»); blank: «владелец»
    "owner_name": "",
    # One line about a feature under a receipt, an answer or a morning, each once, ≤ 1 a day and 3 a week
    # (services/hints); off: none, the owner's too
    "hints": True,
    # A sticker from the public pack hotcherry after the scheduled morning (services/stickers): the guest's own switch,
    # the owner keeps ping_stickers
    "morning_sticker": False,
    # How the bot calls him in the morning's first line («Аня, план на …»); none or blank: no name. A guest's from
    # the Mini App's «Твоё утро» (services/access/setup), his /settings and «зови меня …»
    "call_name": None,
}


_SCHEDULE_KEYS = {
    "morning_time", "deadlines_time", "evening_time", "weekly_time", "monthly_time", "mail_time",
    "rhythm_question_time", "weekly_rhythm_time", "classes_question_time", "sport_time",
}
# Kept by the bot itself (message ids, offers it made) or by their own commands: /settings neither shows nor
# changes them.
_NOT_EDITABLE = {
    "glossary_msg_id": None,
    "memory_facts": [],  # /memory and «запомни: …»
    "memory_refused": [],  # the bot's guesses he took back with «Не то», 30 days (chat_actions/memory)
    # The history and vault tools in his chat (paid second calls): on in the owner's seed, off for a guest
    "history_tools": False,
    # Another person's raw text (messages.text, transcript, the search index): off,
    # only the parsed items stay; on — the day his history is opened to him, with a line to him.
    # The owner's is always kept (services/rights.keeps_raw_text)
    "store_raw_text": False,
    # A guest's answer in the wizard (features/proactive/about): what he does
    "occupation": None,
}
_FLAGS = {"ask_mood", "markets_on", "market_morning",
          "evening_check", "sport", "sport_ucl", "rhythm", "busy_calendar", "asks_capture",
          "vault_out", "mail_watch", "hints", "morning_sticker", "important_undated_weekly", "access_open",
          "tone_swear"}
_RU_WEEKDAYS: dict[str, str] = dict(zip(WEEKDAY_SHORT, WEEKDAY_KEYS, strict=True))


def _weekday(value: Any) -> str:
    key = str(value).strip().lower()
    key = _RU_WEEKDAYS.get(key, key)
    if key not in WEEKDAY_KEYS:
        raise ValueError("день недели: mon..sun или пн..вс")
    return key


def parse_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "1", "да", "on", "вкл"}:
        return True
    if text in {"false", "0", "нет", "off", "выкл"}:
        return False
    raise ValueError("нужно true или false")


def _items(value: Any) -> list[Any]:
    """A JSON list as it is, a string split by commas and spaces («summary,itmo» or «summary itmo»)."""
    if isinstance(value, list):
        return value
    return [v for v in re.split(r"[,\s]+", str(value or "").strip()) if v]


def _hhmm_value(value: Any) -> str:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value).strip(), re.ASCII)  # other digits: no half-converted time
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ValueError("время в формате 19:00")
    return f"{int(m[1]):02d}:{m[2]}"


def _classes_value(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise ValueError('нужен JSON-список: [{"key": "eng", "title": "английский", "day": "mon", '
                         '"start": "10:00", "end": "11:30", "every": "week"}]')
    if len(parse_classes(value)) != len(value):
        raise ValueError("не каждая пара разобрана: нужны key, title, day (mon..sun), start и end (ЧЧ:ММ)")
    keys = [str(e["key"]) for e in value]
    if len(set(keys)) != len(keys):
        raise ValueError("ключи пар повторяются")
    if any(len(f"s:t:{k}".encode()) > 64 for k in keys):
        raise ValueError("слишком длинный ключ пары")
    return value


TEAM_NAME_MAX = 40


def _team_of(text: str) -> dict[str, Any]:
    """«Арсенал: 101» → {"name": "Арсенал", "id": 101}; «Арсенал» alone → {"name": "Арсенал"}: the sport feature
    finds its id on espn.com."""
    name, colon, team_id = text.rpartition(":")
    if not colon:
        name = text
    if not name.strip() or len(name.strip()) > TEAM_NAME_MAX or (colon and not team_id.strip().isdigit()):
        raise ValueError("формат: Севилья, Арсенал или с id: Арсенал:101 (id команды на espn.com)")
    return {"name": name.strip(), "id": int(team_id)} if colon else {"name": name.strip()}


def _sport_teams_value(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):  # records, and a row the Mini App adds as its text «Арсенал: 101»
        teams = []
        for entry in value:
            if isinstance(entry, str):
                teams.append(_team_of(entry))
                continue
            if not (isinstance(entry, dict) and str(entry.get("name") or "").strip()
                    and ("id" not in entry or str(entry.get("id")).isdigit())):
                raise ValueError("каждая команда — {\"name\": \"Севилья\", \"id\": 102}")
            name = str(entry["name"]).strip()[:TEAM_NAME_MAX]
            teams.append({"name": name, "id": int(entry["id"])} if "id" in entry else {"name": name})
        return teams
    return [_team_of(part) for part in str(value).split(",")]


def _schedule_value(value: Any) -> str:
    try:
        parse_schedule(str(value))
    except ValueError as exc:
        raise ValueError("формат: 08:30, sun 18:00 или mon,thu 09:00") from exc
    return str(value).strip().lower()


def _quiet_hours_value(value: Any) -> str:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})", str(value).strip())
    if not m or int(m[1]) > 23 or int(m[3]) > 23 or int(m[2]) > 59 or int(m[4]) > 59:
        raise ValueError("формат: 23:30-08:00")
    if (int(m[1]), int(m[2])) == (int(m[3]), int(m[4])):  # a slip must not switch the night off
        raise ValueError("начало и конец совпадают — тихих часов не было бы вовсе")
    return str(value).strip()


def int_in(low: int, high: int, reason: str) -> Callable[[Any], int]:
    """An integer low..high; reason is the whole complaint (the same for a non-number and one out of range)."""
    def rule(value: Any) -> int:
        try:
            n = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(reason) from exc
        if not low <= n <= high:
            raise ValueError(reason)
        return n
    return rule


MARKET_LIST = 50  # symbols in one of his lists: everyone's go to the source in one URL
TICKER = re.compile(r"[A-Za-z0-9_-]{1,12}")  # a share or a currency; ASCII: a Cyrillic letter takes 6 bytes of the URL
COIN = re.compile(r"[a-z0-9._-]{1,64}")


def _market_list(normalize: Callable[[str], str], symbol: re.Pattern[str] = TICKER) -> Callable[[Any], list[str]]:
    def rule(value: Any) -> list[str]:
        items = value if isinstance(value, list) else str(value).replace(" ", "").split(",")
        found = [normalize(v) for v in (str(v).strip() for v in items) if v]
        if len(found) > MARKET_LIST:
            raise ValueError(f"не больше {MARKET_LIST} штук")
        if bad := next((v for v in found if not symbol.fullmatch(v)), None):
            raise ValueError(f"не похоже на тикер: {bad[:20]}")
        return found
    return rule


def _coin_list(value: Any, current: Any = None) -> list[str]:
    """CoinGecko ids: a known coin, its ticker (btc), or an id with a hyphen (what /markets add probes and lists).
    A coin already in the stored list passes even if unknown, so junk can be removed one by one.
    """
    listed = set(current) if isinstance(current, list) else set()
    out = []
    for v in _market_list(str.lower, COIN)(value):
        coin = TICKER_TO_COIN.get(v, v)
        if coin not in CRYPTO_TICKERS and "-" not in coin and coin not in listed:
            raise ValueError(f"не знаю такую монету: {v}. Например: {', '.join(list(CRYPTO_TICKERS)[:4])}")
        out.append(coin)
    return out


def _alert_pct_value(value: Any) -> float:
    try:
        pct = float(str(value).replace(",", "."))
    except ValueError as exc:
        raise ValueError("нужен процент, например 5") from exc
    if not 0.5 <= pct <= 50:
        raise ValueError("процент от 0,5 до 50")
    return pct


def _quiet_topics_value(value: Any) -> list[str]:
    roles = [topic_role(str(v)) for v in _items(value)]
    unknown = [r for r in roles if r not in KNOWN_ROLES]
    if unknown:
        raise ValueError(f"неизвестные топики: {', '.join(unknown)}")
    # summary, itmo, docs and the topics the bot does not read stay quiet anyway (ALWAYS_QUIET)
    return list(dict.fromkeys([*sorted(HARD_QUIET), "docs", *sorted(UNREAD_ROLES), *roles]))


def _history_topics_value(value: Any) -> list[str]:
    roles = list(dict.fromkeys(topic_role(str(v)) for v in _items(value)))
    unknown = [r for r in roles if r not in KNOWN_ROLES]
    if unknown:
        raise ValueError(f"неизвестные топики: {', '.join(unknown)}")
    if "docs" in roles:
        raise ValueError("docs боту недоступен")
    return roles


def _bot_topic_value(value: Any) -> str:
    role = topic_role(str(value or ""))
    if role not in KNOWN_ROLES or role in ALWAYS_QUIET or role in IGNORED_ROLES or role in UNREAD_ROLES \
            or role == "general":
        raise ValueError("нужен топик бота, например bot (не summary, itmo, docs и не топик, который бот не читает)")
    return role


def _myitmo_hide_value(value: Any) -> list[str]:
    rules = value if isinstance(value, list) else [r for r in str(value or "").split(";") if r.strip()]
    return [" ".join(str(r).lower().split()) for r in rules if str(r).strip()]


def _class_links_value(value: Any) -> dict[str, str]:
    if value in ("", "off", None):
        return {}
    if not isinstance(value, dict):
        raise ValueError('нужен JSON-объект: {"Общее языкознание (лекция)": "https://…"}')
    links = {" ".join(str(k).split()): str(v).strip() for k, v in value.items()}
    if any(not k or not v.startswith(("https://", "http://")) for k, v in links.items()):
        raise ValueError("у каждой пары нужна ссылка https://…")
    return links


def _ping_stickers_value(value: Any) -> str:
    name = str(value or "").strip().removeprefix("https://t.me/addstickers/")
    if name.lower() in ("", "off", "no", "нет", "выкл"):
        return ""
    if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", name):
        raise ValueError("имя пака, например hotcherry, или off")
    return name


def _day_or_none(value: Any) -> str | None:
    return None if value in (None, "", "null", "none") else _weekday(value)


def _gym_days_value(value: Any) -> list[str]:
    items = value if isinstance(value, list) else str(value).replace(" ", "").split(",")
    return [_weekday(v) for v in items if str(v)]


def _deadline_offsets_value(value: Any) -> list[int]:
    items = value if isinstance(value, list) else str(value).replace(" ", "").split(",")
    try:
        offsets = sorted({int(v) for v in items if str(v)}, reverse=True)
    except ValueError as exc:
        raise ValueError("список дней, например 7,3,1,0") from exc
    if any(not 0 <= v <= 60 for v in offsets):
        raise ValueError("дни от 0 до 60")
    return offsets


# The words of important_kinds as he may write them → the stored word (text/importance.KINDS)
_KIND_WORDS = {"экзамен": "экзамен", "экзамены": "экзамен", "зачёт": "зачёт", "зачет": "зачёт", "зачёты": "зачёт",
               "зачеты": "зачёт", "защита": "защита", "защиты": "защита", "кр": "кр", "собес": "собес",
               "собесы": "собес", "собеседование": "собес", "собеседования": "собес"}


def _important_kinds_value(value: Any) -> list[str]:
    items = value if isinstance(value, list) else re.split(r"[,\s]+", str(value or ""))
    words = [str(v).strip().lower() for v in items if str(v).strip()]
    if words in ([], ["off"], ["нет"], ["выкл"]):
        return []
    if any(w not in _KIND_WORDS for w in words):
        raise ValueError("слова из списка: экзамен, зачёт, защита, кр, собес; off — ни одно")
    return list(dict.fromkeys(_KIND_WORDS[w] for w in words))


def _owner_name_value(value: Any) -> str:
    name = " ".join(str(value or "").split())
    if len(name) > 32:
        raise ValueError("имя до 32 символов")
    return name


CALL_NAME_MAX = 30
INVISIBLE = frozenset({"Cc", "Cf"})  # control and format characters: never part of a name


def _call_name_value(value: Any) -> str:
    """One line of any letters (the texts escape it); «off»: no name. Control and format characters go (a NUL, an
    RTL override, a zero-width space): whitespace among them still splits words."""
    raw = str(value or "")
    name = " ".join("".join(c for c in raw if c.isspace() or unicodedata.category(c) not in INVISIBLE).split())
    if len(name) > CALL_NAME_MAX:
        raise ValueError(f"имя до {CALL_NAME_MAX} символов")
    return "" if name.lower() == "off" else name


def _iso_date_or_none(value: Any) -> str | None:
    return None if value in (None, "", "null", "none", "off") else _iso_date_value(value)


def _iso_date_value(value: Any) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError as exc:
        raise ValueError("дата в формате 2026-12-31") from exc


PLAN_SOURCES = ("board", "pin")


def _plan_source_value(value: Any) -> str:
    source = str(value or "").strip().lower()
    if source not in PLAN_SOURCES:
        raise ValueError("board (план — сообщения бота) или pin (план — твои закрепы)")
    return source


# The rule of each core key (the registry's parse): normalized value or ValueError with a Russian reason.
_RULES: dict[str, Callable[..., Any]] = {
    **dict.fromkeys(_SCHEDULE_KEYS, _schedule_value),
    **dict.fromkeys(_FLAGS, parse_flag),
    "quiet_hours": _quiet_hours_value,
    "push_limit": int_in(0, 50, "нужно число от 0 до 50"),
    "market_crypto": _coin_list,
    "market_currencies": _market_list(str.upper),
    "market_shares": _market_list(str.upper),
    "market_alert_pct": _alert_pct_value,
    "market_alert_crypto_pct": _alert_pct_value,
    "training_time": _hhmm_value,
    "quiet_topics": _quiet_topics_value,
    "history_topics": _history_topics_value,
    "history_daily_tokens": int_in(0, 1_000_000, "нужно число токенов от 0 до 1000000"),
    "vault_daily_tokens": int_in(0, 1_000_000, "нужно число токенов от 0 до 1000000"),
    "max_users": int_in(1, 20, "нужно число людей от 1 до 20"),
    "guest_daily_tokens": int_in(1000, 1_000_000, "нужно число токенов от 1000 до 1000000"),
    "guest_monthly_tokens": int_in(10_000, 30_000_000, "нужно число токенов от 10000 до 30000000"),
    "open_daily_joins": int_in(1, 20, "нужно число входов от 1 до 20"),
    "guest_daily_messages": int_in(10, 1000, "нужно число сообщений от 10 до 1000"),
    "guest_daily_files": int_in(1, 100, "нужно число файлов от 1 до 100"),
    "owner_name": _owner_name_value,
    "call_name": _call_name_value,
    "bot_topic": _bot_topic_value,
    "classes": _classes_value,
    "myitmo_hide": _myitmo_hide_value,
    "class_links": _class_links_value,
    "ping_stickers": _ping_stickers_value,
    "itmo_day": _day_or_none,
    "lab_day": _day_or_none,
    "gym_days": _gym_days_value,
    "deadline_offsets": _deadline_offsets_value,
    "important_offsets": _deadline_offsets_value,
    "important_kinds": _important_kinds_value,
    "gym_goal_date": _iso_date_or_none,
    "sport_days": int_in(1, 30, "нужно число дней от 1 до 30"),
    "sport_teams": _sport_teams_value,
    "plan_source": _plan_source_value,
    "tone": tone.level_of,
}


NEEDS_CURRENT = frozenset({"market_crypto"})  # rules that judge a change against the stored value


def _check(key: str, value: Any, current: Any = None) -> Any:
    """The rule of one core key (the registry's parse): normalized value or ValueError with a Russian reason."""
    rule = _RULES.get(key)
    if rule is None:
        raise ValueError("для этой настройки нет проверки — менять её через /settings нельзя")
    return rule(value, current) if key in NEEDS_CURRENT else rule(value)


REGISTRY: dict[str, SettingSpec] = {}
FALLBACK: dict[str, SettingSpec] = {}  # the core's own spec of a key, kept when a feature takes the key over


def register(*specs: SettingSpec, group: str = "") -> None:
    """Add keys (core here, features from Feature.settings(), with the feature's group); the same key twice must
    mean the same thing. A feature may take over a key with a core fallback: same default and editability, its doc,
    the core's rule (and kind, screen and row) unless it brings its own."""
    for spec in specs:
        if group and not spec.group:
            spec = replace(spec, group=GROUPS.get(group, group))
        if spec.key in _TITLES:
            spec = replace(spec, title=_TITLES[spec.key])
        core = FALLBACK.get(spec.key)
        if core is not None:
            if spec.default != core.default or spec.editable != core.editable:
                raise ValueError(f"setting {spec.key} differs from the core fallback")
            REGISTRY[spec.key] = replace(spec, parse=spec.parse or core.parse, kind=spec.kind or core.kind,
                                         screen=spec.screen or core.screen, row=spec.row or core.row,
                                         group=spec.group or core.group)
            continue
        known = REGISTRY.get(spec.key)
        if known is not None:
            if replace(spec, group=known.group) != known:  # the group is a label, not a different setting
                raise ValueError(f"setting {spec.key} registered twice with different specs")
            spec = replace(spec, group=spec.group or known.group)
        REGISTRY[spec.key] = spec
        DEFAULT_SETTINGS.setdefault(spec.key, spec.default)


def documented(key: str, doc: str) -> SettingSpec:
    """A feature's declaration of a key the core keeps a fallback for: the default and rule stay the core's."""
    core = FALLBACK[key]
    return SettingSpec(key, core.default, None, core.editable, doc, core.title if core.title != key else "")


def _rule(key: str) -> Callable[..., Any]:
    return lambda value, current=None: _check(key, value, current)


# The «Время» screen: key → Russian title
_TIME_SCREEN = {
    "morning_time": "Утренний план",
    "deadlines_time": "Дедлайны",
    "evening_time": "Вечерний итог",
    "weekly_time": "Недельный итог",
    "monthly_time": "Месячный итог",
    "quiet_hours": "Тихие часы",
    "push_limit": "Пингов в день",
    "deadline_offsets": "За сколько дней напоминать о дедлайне",
    "important_offsets": "Важные: за сколько дней напоминать",
    "important_kinds": "Важные сами по виду",
    "call_name": "Как звать",
}
# Core keys no feature declares: key → (title, a short hint) for the Mini App's form (/settings shows the hint too)
_CORE_TEXTS = {
    "important_offsets": ("", "дни до срока важного дела, вместе с обычными"),
    "important_kinds": ("", "такие дела важные без слова: экзамен, зачёт, защита, кр, собес"),
    "call_name": ("", "имя в первой строке утреннего плана; пусто — без имени"),
    "tone": ("Тон", "как я пишу: спокойный, свой или дерзкий; факты и даты не меняются"),
    "tone_swear": ("Можно мат", "только при тоне «свой» или «дерзкий»"),
    "important_undated_weekly": ("Важное без даты в итоге недели",
                                 "одна строка в воскресном итоге, до трёх дел; выкл — о делах без даты бот молчит"),
    "max_users": ("Мест в боте", "людей в планере, с тобой; чтобы пустить ещё одного, нужно свободное место"),
    "guest_daily_tokens": ("Токены гостя в день",
                           "на гостя за день; общий потолок гостей — это число × места в боте"),
    "guest_monthly_tokens": ("Токены гостя в месяц",
                             "на гостя за месяц; поднимай вместе с дневным, иначе месяц кончится за дни"),
    "access_open": ("Свободный вход",
                    "вход без заявки, с потолками; пока включает только /bug 2 в день, сам вход — следующим шагом"),
    "open_daily_joins": ("Входов в день", "сколько людей за сутки входят сами при свободном входе; пока не действует"),
    "guest_daily_messages": ("Сообщений гостя в день", "сверх — одна строка «на сегодня всё» и тишина до полуночи"),
    "guest_daily_files": ("Файлов гостя в день", "фото и PDF из чата и Mini App вместе"),
    "owner_name": ("Имя владельца в текстах", "как тебя зовут в сообщениях другим людям; пусто — «владелец»"),
    "plan_source": ("Где план", "board — посты бота в summary и itmo; pin — твои закрепы, как раньше"),
    "asks_capture": ("Новости из «бот» в план", "новость уходит в план с квитанцией; выкл — бот только отвечает"),
    "bot_topic": ("Топик «бот»", "в каком топике бот ведёт диалог"),
    "busy_calendar": ("Занятость в календаре", "блоки «Занят» для пар, фокуса, тренировок и собесов, без названий"),
    "class_links": ("Ссылки на пары", "предмет (вид) → ссылка на онлайн-пару, JSON-объект"),
    "history_daily_tokens": ("Токены на историю в день", "второй вызов модели в ответах по истории и /q"),
    "history_topics": ("Топики для вопросов по истории", "где бот ищет сообщения и пункты, docs — никогда"),
    "hints": ("Подсказки о возможностях", "строка под квитанцией или ответом, не чаще раза в день и трёх в неделю"),
    "morning_sticker": ("Стикер к утру", "после утреннего плана бот присылает случайный стикер из пака hotcherry"),
    "lab_day": ("День лаб", "день недели, когда делаешь лабы; пусто — день ИТМО"),
    "markets_on": ("Рынки", "котировки в утре, алерт и /markets; выкл — молчат"),
    "ping_stickers": ("Стикеры к пингам записи", "имя публичного пака или off"),
    "quiet_topics": ("Тихие топики", "роли топиков, где бот молчит: его сообщения уходят в ленту"),
    "training_time": ("Время тренировки", "для тренировок без времени, ЧЧ:ММ"),
    "vault_daily_tokens": ("Токены на заметки в день", "второй вызов модели при поиске по Obsidian"),
}
CORE_GROUP = "Основное"
# «Все настройки»: a feature's group and a key's label as a person reads them — a word
# and a short phrase; the doc stays the hint of /settings. Three features of study are one group.
GROUPS = {"board": "План", "group": "Беседа", "homework": "Задания", "links": "Зал и день ИТМО", "mail": "Почта",
          "markets": "Рынки", "myitmo": "Учёба", "phrase": "Фраза дня", "praise": "Похвала", "proactive": "Сводки",
          "rhythm": "Ритм", "schedule": "Учёба", "signup": "Запись", "sport": "Спорт", "study": "Учёба"}
_TITLES = {
    "watch_sheets": "Таблицы записи", "watch_group": "Таблицы записи в беседе",
    "watch_subjects": "Предметы таблиц записи", "watch_teachers": "Любимые преподаватели",  # hidden: /undo says them
    "plan_board": "Живой план в топиках", "bot_pins": "Бот закрепляет план сам", "plan_pin_days": "Дней в окне",
    "group_relay": "Пункты учёбы в беседу", "group_ask": "Модель отвечает на @бот",
    "group_capture": "Переносы и дедлайны из беседы", "group_daily": "Сообщений в день",
    "group_daily_tokens": "Токены беседы в день", "group_hide": "Скрыть пары в беседе",
    "group_morning": "Утро в беседу", "group_praise": "Похвала в беседе", "group_quiet": "Тихие часы в беседе",
    "share_default": "Мои дела учёбы группе",
    "homework_docs": "Документы с заданиями", "homework_site": "Дисциплины сайта заданий",
    "gym_days": "Дни зала", "gym_goal_date": "Дата цели по залу", "itmo_day": "День ИТМО",
    "mail_time": "Сводка почты", "mail_watch": "Письма по откликам сразу",
    "ai_radar": "AI-радар", "ai_radar_count": "Статей в AI-радаре", "ai_radar_time": "Время AI-радара",
    "ai_limits": "Радар лимитов", "ai_limits_max": "Пингов радара лимитов в сутки",
    "dividends": "Дивиденды", "market_alert_pct": "Порог алерта по акциям",
    "market_alert_crypto_pct": "Порог алерта по крипте", "market_crypto": "Монеты",
    "market_currencies": "Валюты ЦБ", "market_morning": "Рынки в утре", "market_shares": "Акции",
    "myitmo_hide": "Скрыть пары my.itmo", "study_hide": "Скрыть пары по слову",
    "praise": "Похвала за дела плана", "praise_sound": "Звук после похвалы", "praise_sticker": "Стикер за сделанное",
    "ask_mood": "Оценка дня вечером", "evening_check": "Вечер — проверка плана",
    "vault_out": "Итоги в Obsidian",
    "rhythm": "Вопросы Ритма", "rhythm_question_time": "Вопрос Ритма за день",
    "weekly_rhythm_time": "Портрет недели Ритма",
    "classes": "Постоянные пары", "classes_question_time": "Вопрос о нерегулярных парах",
    "sport": "Футбол в плане", "sport_days": "Горизонт матчей, дней", "sport_teams": "Команды",
    "sport_time": "Обновление матчей", "sport_ucl": "Вся Лига чемпионов",
    "memory_extract": "Бот сам замечает факты",
    "phrase_on": "Фраза дня в утре", "phrase_themes": "Темы фразы дня", "phrases": "Свои фразы дня",
}
# The Mini App's screens: key → screen. A feature's
# own key (study_hide, dividends) says its screen itself.
_SCREENS = {
    **dict.fromkeys((*_TIME_SCREEN, "hints", "morning_sticker", "tone", "tone_swear"), "time"),
    **dict.fromkeys(("class_links", "myitmo_hide", "lab_day"), "study"),
    **dict.fromkeys(("gym_days", "training_time", "gym_goal_date", "sport", "sport_ucl", "sport_teams", "sport_days",
                     "sport_time"), "sport"),
    **dict.fromkeys(("markets_on", "market_morning", "market_crypto", "market_currencies", "market_shares",
                     "market_alert_pct", "market_alert_crypto_pct"), "money"),
}
# Lists of records as a row each: key → the record's form; gym_days are weekday chips
_ROWS = {"class_links": "link", "sport_teams": "team",
         **dict.fromkeys(("myitmo_hide", "market_crypto", "market_currencies", "market_shares", "history_topics",
                          "quiet_topics"), "text")}
_KIND = {**dict.fromkeys(_ROWS, "rows"), "gym_days": "weekdays", "important_offsets": "days"}

register(*(SettingSpec(k, v, _rule(k), doc=_CORE_TEXTS.get(k, ("", ""))[1],
                       title=_TIME_SCREEN.get(k) or _CORE_TEXTS.get(k, ("", ""))[0],
                       kind=_KIND.get(k, ""), screen=_SCREENS.get(k, ""), row=_ROWS.get(k, ""), group=CORE_GROUP)
               for k, v in DEFAULT_SETTINGS.items() if k not in _NOT_EDITABLE))
register(*(SettingSpec(k, v, None, editable=False, group=CORE_GROUP) for k, v in _NOT_EDITABLE.items()))
FALLBACK.update(REGISTRY)

KINDS = ("flag", "time", "schedule", "hours", "int", "days", "list", "text", "json", "rows", "weekdays")
_JSON_KEYS = {"classes"}  # records edited as JSON like /settings (no form of its own)
_TEXT_KEYS = {"market_alert_pct", "market_alert_crypto_pct"}  # a default of 5, but the rule takes 2,5


def kind_of(spec: SettingSpec) -> str:
    """The form control of a key: its own kind (rows, weekdays), else from the rule (hours, days, JSON) and the
    default's type."""
    if spec.kind:
        return spec.kind
    default = spec.default
    if spec.key == "quiet_hours":
        return "hours"
    if spec.key == "deadline_offsets":
        return "days"
    if spec.key in _JSON_KEYS or isinstance(default, dict):
        return "json"
    if spec.key in _TEXT_KEYS:
        return "text"
    if isinstance(default, bool):
        return "flag"
    if isinstance(default, int):
        return "int"
    if isinstance(default, list):
        return "list"
    if isinstance(default, str) and re.fullmatch(r"\d{2}:\d{2}", default):
        return "time"
    if spec.key in _SCHEDULE_KEYS:
        return "schedule"
    return "text"


def editable_keys() -> list[str]:
    return sorted(k for k, s in REGISTRY.items() if s.editable)


def internal_keys() -> set[str]:
    return {k for k, s in REGISTRY.items() if not s.editable}


INTERNAL_SETTINGS = internal_keys()  # registered core keys /settings never shows


def default_of(key: str) -> Any:
    """A copy: a caller appending to a default list must not change the default for everyone."""
    spec = REGISTRY.get(key)
    return copy.deepcopy(spec.default) if spec is not None else None


def title_of(key: str) -> str:
    """A key as a person reads it («Скрыть пары по слову»); a key outside the registry stays as it is."""
    spec = REGISTRY.get(key)
    return spec.title if spec is not None else key


def is_known(key: str) -> bool:
    return key in REGISTRY or key.startswith(STATE)


def validate_setting(key: str, value: Any, current: Any = None) -> Any:
    """Normalized value for /settings, or ValueError with a short Russian reason. Every key has its own rule:
    an unchecked value can silently switch off a rule of the owner (quiet topics) or break a job.
    `current` is the stored value; only the rules in NEEDS_CURRENT read it.
    """
    spec = REGISTRY.get(key)
    if spec is None:
        raise ValueError("нет такой настройки")
    if not spec.editable:
        raise ValueError("эту настройку бот ведёт сам, через /settings она не меняется")
    if spec.parse is None:
        raise ValueError("для этой настройки нет проверки — менять её через /settings нельзя")
    if key in NEEDS_CURRENT:
        return spec.parse(value, current)
    return spec.parse(value)
