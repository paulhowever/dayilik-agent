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
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from planner.text.dates import WEEKDAY_KEYS, WEEKDAY_SHORT
from planner.text.schedule import parse_schedule
from planner.topics import ALWAYS_QUIET, HARD_QUIET, IGNORED_ROLES, KNOWN_ROLES, topic_role

log = logging.getLogger(__name__)

STATE = "state:"  # prefix of the bot's own bookkeeping keys


@dataclass(frozen=True)
class SettingSpec:
    key: str
    default: Any
    parse: Callable[[Any], Any] | None = None  # None: no rule, so /settings cannot change it
    editable: bool = True  # False: kept by the bot or another command (/watch, /memory), hidden from /settings
    doc: str = ""


DEFAULT_SETTINGS: dict[str, Any] = {
    "morning_time": "10:00",
    "deadlines_time": "10:05",  # right after the morning plan
    "evening_time": "22:00",
    "weekly_time": "sun 18:00",
    "monthly_time": "12:00",
    "mail_time": "mon,thu 10:30",
    "rhythm_question_time": "20:00",
    "rhythm": False,
    "quiet_hours": "23:30-08:00",
    "push_limit": 6,
    "itmo_day": None,
    "inbox_thread_id": 0,
    "auto_delete_inbox": False,
    "inbox": False,
    "ask_mood": True,
    "evening_check": True,
    "glossary_msg_id": None,
    "gym_days": [],
    "gym_goal_date": None,
    "training_time": "19:00",  # trainings without a time
    "deadline_offsets": [7, 3, 1, 0],
    "lab_day": None,
    "confirm_cards": False,
    "classes_question_time": "sun 17:30",
    "classes_ask": False,
    # Fixed classes. every: "week" = weekly recurring event; "irregular" = every 2-3 weeks, asked on Sunday.
    "classes": [],
    "weekly_rhythm_time": "sun 18:30",
    "me_review_time": "sat 12:00",
    "quiet_topics": ["summary", "itmo", "it", "work", "me", "gym", "docs"],
    "bot_topic": "bot",
    "market_morning": True,
    "market_crypto": ["bitcoin", "ethereum"],
    "market_currencies": ["USD"],
    "market_shares": [],
    "market_alert_pct": 5,
    "market_alert_crypto_pct": 8,
    "sport": False,
    "myitmo_hide": [],  # my.itmo lessons not to show, e.g. «чт python лаба» (all words in the title, weekday)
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
    "asks_capture": True,
    "undated_time": "sun 17:00",
    # Closed days, weeks and months as markdown in data/vault_out, pulled by the owner's Mac into his vault
    "vault_out": False,
}


_SCHEDULE_KEYS = {
    "morning_time", "deadlines_time", "evening_time", "weekly_time", "monthly_time", "mail_time",
    "rhythm_question_time", "weekly_rhythm_time", "me_review_time", "classes_question_time", "sport_time",
    "undated_time",
}
# Kept by the bot itself (message ids, offers it made) or by their own commands: /settings neither shows nor
# changes them.
_NOT_EDITABLE = {
    "glossary_msg_id": None,
    "memory_facts": [],  # /memory and «запомни: …»
}
_FLAGS = {"inbox", "auto_delete_inbox", "ask_mood", "market_morning", "confirm_cards", "classes_ask",
          "evening_check", "sport", "sport_ucl", "rhythm", "busy_calendar", "asks_capture",
          "vault_out"}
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
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value).strip())
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ValueError("время в формате 19:00")
    return f"{int(m[1]):02d}:{m[2]}"


def _classes_value(value: Any) -> list[dict[str, Any]]:
    from planner.features.schedule.service import parse_classes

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


def _sport_teams_value(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        teams = []
        for entry in value:
            if not (isinstance(entry, dict) and str(entry.get("name") or "").strip()
                    and str(entry.get("id")).isdigit()):
                raise ValueError("каждая команда — {\"name\": \"Севилья\", \"id\": 102}")
            teams.append({"name": str(entry["name"]).strip(), "id": int(entry["id"])})
        return teams
    teams = []
    for part in str(value).split(","):
        name, _, team_id = part.rpartition(":")
        if not name.strip() or not team_id.strip().isdigit():
            raise ValueError("…")
        teams.append({"name": name.strip(), "id": int(team_id)})
    return teams


def _check(key: str, value: Any) -> Any:
    """The rule of one core key (the registry's parse): normalized value or ValueError with a Russian reason."""
    if key in _SCHEDULE_KEYS:
        try:
            parse_schedule(str(value))
        except ValueError as exc:
            raise ValueError("формат: 08:30, sun 18:00 или mon,thu 09:00") from exc
        return str(value).strip().lower()
    if key == "quiet_hours":
        m = re.fullmatch(r"(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})", str(value).strip())
        if not m or int(m[1]) > 23 or int(m[3]) > 23 or int(m[2]) > 59 or int(m[4]) > 59:
            raise ValueError("формат: 23:30-08:00")
        return str(value).strip()
    if key == "push_limit":
        try:
            limit = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("нужно число от 0 до 50") from exc
        if not 0 <= limit <= 50:
            raise ValueError("нужно число от 0 до 50")
        return limit
    if key in {"market_crypto", "market_currencies", "market_shares"}:
        items = value if isinstance(value, list) else str(value).replace(" ", "").split(",")
        cleaned = [str(v).strip() for v in items if str(v).strip()]
        return [v.lower() for v in cleaned] if key == "market_crypto" else [v.upper() for v in cleaned]
    if key in {"market_alert_pct", "market_alert_crypto_pct"}:
        try:
            pct = float(str(value).replace(",", "."))
        except ValueError as exc:
            raise ValueError("нужен процент, например 5") from exc
        if not 0.5 <= pct <= 50:
            raise ValueError("процент от 0,5 до 50")
        return pct
    if key in _FLAGS:
        return parse_flag(value)
    if key == "training_time":
        return _hhmm_value(value)
    if key == "quiet_topics":
        roles = [topic_role(str(v)) for v in _items(value)]
        unknown = [r for r in roles if r not in KNOWN_ROLES]
        if unknown:
            raise ValueError(f"неизвестные топики: {', '.join(unknown)}")
        return list(dict.fromkeys([*sorted(HARD_QUIET), "docs", *roles]))
    if key == "history_topics":
        roles = list(dict.fromkeys(topic_role(str(v)) for v in _items(value)))
        unknown = [r for r in roles if r not in KNOWN_ROLES]
        if unknown:
            raise ValueError(f"неизвестные топики: {', '.join(unknown)}")
        if "docs" in roles:
            raise ValueError("docs боту недоступен")
        return roles
    if key in ("history_daily_tokens", "vault_daily_tokens"):
        try:
            tokens = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("нужно число токенов от 0 до 1000000") from exc
        if not 0 <= tokens <= 1_000_000:
            raise ValueError("нужно число токенов от 0 до 1000000")
        return tokens
    if key == "bot_topic":
        role = topic_role(str(value or ""))
        if role not in KNOWN_ROLES or role in ALWAYS_QUIET or role in IGNORED_ROLES:
            raise ValueError("…")
        return role
    if key == "classes":
        return _classes_value(value)
    if key == "myitmo_hide":
        rules = value if isinstance(value, list) else [r for r in str(value or "").split(";") if r.strip()]
        return [" ".join(str(r).lower().split()) for r in rules if str(r).strip()]
    if key == "ping_stickers":
        name = str(value or "").strip().removeprefix("https://t.me/addstickers/")
        if name.lower() in ("", "off", "no", "нет", "выкл"):
            return ""
        if not re.fullmatch(r"[A-Za-z0-9_]{1,64}", name):
            raise ValueError("имя пака, например hotcherry, или off")
        return name
    if key in {"itmo_day", "lab_day"}:
        return None if value in (None, "", "null", "none") else _weekday(value)
    if key == "gym_days":
        items = value if isinstance(value, list) else str(value).replace(" ", "").split(",")
        return [_weekday(v) for v in items if str(v)]
    if key == "deadline_offsets":
        items = value if isinstance(value, list) else str(value).replace(" ", "").split(",")
        try:
            offsets = sorted({int(v) for v in items if str(v)}, reverse=True)
        except ValueError as exc:
            raise ValueError("список дней, например 7,3,1,0") from exc
        if any(not 0 <= v <= 60 for v in offsets):
            raise ValueError("дни от 0 до 60")
        return offsets
    if key == "gym_goal_date":
        try:
            return date.fromisoformat(str(value)).isoformat()
        except ValueError as exc:
            raise ValueError("дата в формате 2026-12-31") from exc
    if key == "sport_days":
        try:
            days = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("нужно число дней от 1 до 30") from exc
        if not 1 <= days <= 30:
            raise ValueError("нужно число дней от 1 до 30")
        return days
    if key == "sport_teams":
        return _sport_teams_value(value)
    if key == "inbox_thread_id":
        try:
            return max(0, int(value))
        except (TypeError, ValueError) as exc:
            raise ValueError("…") from exc
    raise ValueError("для этой настройки нет проверки — менять её через /settings нельзя")


REGISTRY: dict[str, SettingSpec] = {}
FALLBACK: dict[str, SettingSpec] = {}  # the core's own spec of a key, kept when a feature takes the key over


def register(*specs: SettingSpec) -> None:
    for spec in specs:
        core = FALLBACK.get(spec.key)
        if core is not None:
            if spec.default != core.default or spec.editable != core.editable:
                raise ValueError(f"setting {spec.key} differs from the core fallback")
            REGISTRY[spec.key] = spec if spec.parse is not None else replace(spec, parse=core.parse)
            continue
        known = REGISTRY.get(spec.key)
        if known is not None and known != spec:
            raise ValueError(f"setting {spec.key} registered twice with different specs")
        REGISTRY[spec.key] = spec
        DEFAULT_SETTINGS.setdefault(spec.key, spec.default)


def documented(key: str, doc: str) -> SettingSpec:
    """A feature's declaration of a key the core keeps a fallback for: the default and rule stay the core's."""
    core = FALLBACK[key]
    return SettingSpec(key, core.default, None, core.editable, doc)


def _rule(key: str) -> Callable[[Any], Any]:
    return lambda value: _check(key, value)


register(*(SettingSpec(k, v, _rule(k)) for k, v in DEFAULT_SETTINGS.items() if k not in _NOT_EDITABLE))
register(*(SettingSpec(k, v, None, editable=False) for k, v in _NOT_EDITABLE.items()))
FALLBACK.update(REGISTRY)


def editable_keys() -> list[str]:
    return sorted(k for k, s in REGISTRY.items() if s.editable)


def internal_keys() -> set[str]:
    return {k for k, s in REGISTRY.items() if not s.editable}


INTERNAL_SETTINGS = internal_keys()  # registered core keys /settings never shows


def default_of(key: str) -> Any:
    """A copy: a caller appending to a default list must not change the default for everyone."""
    spec = REGISTRY.get(key)
    return copy.deepcopy(spec.default) if spec is not None else None


def is_known(key: str) -> bool:
    return key in REGISTRY or key.startswith(STATE)


def validate_setting(key: str, value: Any) -> Any:
    spec = REGISTRY.get(key)
    if spec is None:
        raise ValueError("нет такой настройки")
    if not spec.editable:
        raise ValueError("эту настройку бот ведёт сам, через /settings она не меняется")
    if spec.parse is None:
        raise ValueError("для этой настройки нет проверки — менять её через /settings нельзя")
    return spec.parse(value)
