
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from planner.clock import Clock
from planner.db import Database
from planner.models import PlanEventKind
from planner.topics import HARD_QUIET, KNOWN_ROLES, thread_from_key, thread_key, topic_role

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
    "auto_categories": [],
    "auto_offered": [],
    "itmo_day": None,
    "inbox_thread_id": 0,
    "auto_delete_inbox": False,
    "inbox": True,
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
    "week_pin_msg_id": None,
    "quiet_topics": ["summary", "itmo", "it", "work", "me", "gym", "docs"],
    "bot_topic": "bot",
    "week_board": False,
    "market_morning": True,
    "market_crypto": ["bitcoin", "ethereum"],
    "market_currencies": ["USD"],
    "market_shares": [],
    "market_alert_pct": 5,
    "market_alert_crypto_pct": 8,
    "sport": False,
    "praise": True,
    "praise_sound": True,
    "myitmo_hide": [],  # my.itmo lessons not to show, e.g. «чт python лаба» (all words in the title, weekday)
    "ping_stickers": "",  # a public sticker pack: after the morning brief, the monthly digest, sign-up pings
    "sport_ucl": False,
    "sport_teams": [],
    "sport_days": 14,
    "sport_time": "06:00",
}


_SCHEDULE_KEYS = {
    "morning_time", "deadlines_time", "evening_time", "weekly_time", "monthly_time", "mail_time",
    "rhythm_question_time", "weekly_rhythm_time", "me_review_time", "classes_question_time", "sport_time",
}
INTERNAL_SETTINGS = {"glossary_msg_id", "week_pin_msg_id", "auto_categories", "auto_offered"}
_FLAGS = {"inbox", "auto_delete_inbox", "ask_mood", "market_morning", "confirm_cards", "classes_ask", "week_board",
          "evening_check", "sport", "sport_ucl", "praise", "praise_sound", "rhythm"}
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_RU_WEEKDAYS = {"пн": "mon", "вт": "tue", "ср": "wed", "чт": "thu", "пт": "fri", "сб": "sat", "вс": "sun"}


def _weekday(value: Any) -> str:
    key = str(value).strip().lower()
    key = _RU_WEEKDAYS.get(key, key)
    if key not in _WEEKDAYS:
        raise ValueError("день недели: mon..sun или пн..вс")
    return key


def _flag(value: Any) -> bool:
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


def validate_setting(key: str, value: Any) -> Any:
    if key not in DEFAULT_SETTINGS:
        raise ValueError("нет такой настройки")
    if key in INTERNAL_SETTINGS:
        raise ValueError("эту настройку бот ведёт сам, через /settings она не меняется")
    if key in _SCHEDULE_KEYS:
        from planner.scheduler import parse_schedule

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
        return _flag(value)
    if key == "training_time":
        return _hhmm_value(value)
    if key == "quiet_topics":
        roles = [topic_role(str(v)) for v in _items(value)]
        unknown = [r for r in roles if r not in KNOWN_ROLES]
        if unknown:
            raise ValueError(f"неизвестные топики: {', '.join(unknown)}")
        return list(dict.fromkeys([*sorted(HARD_QUIET), *roles]))
    if key == "bot_topic":
        role = topic_role(str(value or ""))
        if role not in KNOWN_ROLES or role in HARD_QUIET:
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


class KVSettings:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.seen: dict[str, Any] = {}  # the last value read or written, for sync code (the parser)

    async def get(self, key: str) -> Any:
        row = await self.db.fetchone("SELECT value FROM settings WHERE key = ?", (key,))
        value = DEFAULT_SETTINGS.get(key) if row is None else json.loads(row[0])
        self.seen[key] = value
        return value

    async def set(self, key: str, value: Any) -> None:
        await self.db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self.seen[key] = value

    async def all(self) -> dict[str, Any]:
        data = dict(DEFAULT_SETTINGS)
        for row in await self.db.fetchall("SELECT key, value FROM settings"):
            data[row[0]] = json.loads(row[1])
        self.seen.update(data)
        return data


class GlossaryRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def all(self) -> dict[str, str]:
        rows = await self.db.fetchall("SELECT short, full FROM glossary ORDER BY short")
        return {r[0]: r[1] for r in rows}

    async def upsert_many(self, entries: dict[str, str], source: str) -> None:
        await self.db.executemany(
            "INSERT INTO glossary (short, full, source) VALUES (?, ?, ?)"
            " ON CONFLICT (short) DO UPDATE SET full = excluded.full, source = excluded.source",
            [(k.lower(), v, source) for k, v in entries.items()],
        )

    async def seed(self, entries: dict[str, str]) -> None:
        await self.db.executemany(
            "INSERT OR IGNORE INTO glossary (short, full, source) VALUES (?, ?, 'seed')",
            [(k.lower(), v) for k, v in entries.items()],
        )


@dataclass
class Topic:
    thread_id: int | None
    name: str
    role: str


class TopicsRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def upsert(self, thread_id: int | None, name: str, role: str | None = None) -> Topic:
        role = role or topic_role(name)
        await self.db.execute(
            "INSERT INTO topics (thread_id, name, role) VALUES (?, ?, ?)"
            " ON CONFLICT (thread_id) DO UPDATE SET name = excluded.name, role = excluded.role",
            (thread_key(thread_id), name, role),
        )
        return Topic(thread_id, name, role)

    async def rename(self, thread_id: int | None, name: str) -> None:
        """A topic renamed in Telegram keeps its role unless the new name itself means a known role
        («бот» → «asks» is still the bot's chat; «заметки» → «итмо» becomes itmo)."""
        new_role = topic_role(name)
        current = await self.role_for(thread_id)
        if current is not None and new_role not in KNOWN_ROLES:
            await self.db.execute("UPDATE topics SET name = ? WHERE thread_id = ?", (name, thread_key(thread_id)))
            return
        await self.upsert(thread_id, name, new_role)

    async def learn(self, thread_id: int | None, name: str) -> None:
        """Remember a topic seen in forum service data without overriding a manual /topic binding."""
        await self.db.execute(
            "INSERT OR IGNORE INTO topics (thread_id, name, role) VALUES (?, ?, ?)",
            (thread_key(thread_id), name, topic_role(name)),
        )

    async def role_for(self, thread_id: int | None) -> str | None:
        row = await self.db.fetchone("SELECT role FROM topics WHERE thread_id = ?", (thread_key(thread_id),))
        if row:
            return row[0]
        return "general" if thread_id is None else None

    async def thread_for(self, role: str) -> int | None:
        """Thread id for a role; General and unknown roles map to None (the General topic)."""
        row = await self.db.fetchone("SELECT thread_id FROM topics WHERE role = ? ORDER BY thread_id LIMIT 1", (role,))
        return thread_from_key(row[0]) if row else None

    async def known(self, role: str) -> bool:
        return await self.db.fetchone("SELECT 1 FROM topics WHERE role = ?", (role,)) is not None

    async def all(self) -> list[Topic]:
        rows = await self.db.fetchall("SELECT thread_id, name, role FROM topics ORDER BY thread_id")
        return [Topic(thread_from_key(r[0]), r[1], r[2]) for r in rows]


class UsageRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def incr(self, day: date, provider: str) -> int:
        await self.db.execute(
            "INSERT INTO llm_usage (day, provider, calls) VALUES (?, ?, 1)"
            " ON CONFLICT (day, provider) DO UPDATE SET calls = calls + 1",
            (day.isoformat(), provider),
        )
        return await self.get(day, provider)

    async def get(self, day: date, provider: str) -> int:
        value = await self.db.fetchval(
            "SELECT calls FROM llm_usage WHERE day = ? AND provider = ?", (day.isoformat(), provider)
        )
        return int(value or 0)


@dataclass
class PendingInput:
    id: int
    chat_id: int
    prompt_msg_id: int
    kind: str
    item_id: int | None
    payload: dict[str, Any]


class PendingRepo:
    """Bot prompts that wait for a typed reply ("напиши время")."""

    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock

    async def add(
        self, chat_id: int, prompt_msg_id: int, kind: str, item_id: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        await self.db.execute(
            "INSERT OR REPLACE INTO pending_inputs (chat_id, prompt_msg_id, kind, item_id, payload, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (chat_id, prompt_msg_id, kind, item_id, json.dumps(payload or {}, ensure_ascii=False),
             self.clock.now().isoformat()),
        )

    async def get(self, chat_id: int, prompt_msg_id: int) -> PendingInput | None:
        row = await self.db.fetchone(
            "SELECT * FROM pending_inputs WHERE chat_id = ? AND prompt_msg_id = ?", (chat_id, prompt_msg_id)
        )
        if row is None:
            return None
        return PendingInput(row["id"], row["chat_id"], row["prompt_msg_id"], row["kind"], row["item_id"],
                            json.loads(row["payload"]))

    async def delete(self, pending_id: int) -> None:
        await self.db.execute("DELETE FROM pending_inputs WHERE id = ?", (pending_id,))


class MutesRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def mute(self, topic: str, until: datetime | None) -> None:
        await self.db.execute(
            "INSERT INTO mutes (topic, until) VALUES (?, ?) ON CONFLICT (topic) DO UPDATE SET until = excluded.until",
            (topic, until.isoformat() if until else None),
        )

    async def unmute(self, topic: str) -> None:
        await self.db.execute("DELETE FROM mutes WHERE topic = ?", (topic,))

    async def is_muted(self, topic: str, now: datetime) -> bool:
        row = await self.db.fetchone("SELECT until FROM mutes WHERE topic = ?", (topic,))
        if row is None:
            return False
        return row[0] is None or datetime.fromisoformat(row[0]) > now

    async def all(self) -> dict[str, str | None]:
        return {r[0]: r[1] for r in await self.db.fetchall("SELECT topic, until FROM mutes")}


class PlanEventsRepo:
    """Plan-vs-fact facts for the Rhythm module."""

    def __init__(self, db: Database, clock: Clock) -> None:
        self.db = db
        self.clock = clock

    async def add(
        self, kind: PlanEventKind, item_id: int | None, planned_for: date | None = None,
        meta: dict[str, Any] | None = None, *, group_id: str | None = None,
    ) -> int:
        return await self.db.execute(
            "INSERT INTO plan_events (ts, kind, item_id, planned_for, meta, group_id) VALUES (?, ?, ?, ?, ?, ?)",
            (self.clock.now().isoformat(), PlanEventKind(kind).value, item_id,
             planned_for.isoformat() if planned_for else None, json.dumps(meta or {}, ensure_ascii=False), group_id),
        )

    async def forget_group(self, group_id: str, item_id: int | None = None) -> None:
        """Take back the facts an undone action group wrote (only one item's, when item_id is given)."""
        sql, params = "DELETE FROM plan_events WHERE group_id = ?", [group_id]
        if item_id is not None:
            sql, params = sql + " AND item_id = ?", [group_id, item_id]
        await self.db.execute(sql, params)

    async def forget_last(self, kind: PlanEventKind, item_id: int) -> None:
        await self.db.execute(
            "DELETE FROM plan_events WHERE id = (SELECT MAX(id) FROM plan_events WHERE kind = ? AND item_id = ?)",
            (PlanEventKind(kind).value, item_id))

    async def since(self, since: datetime) -> list[dict[str, Any]]:
        rows = await self.db.fetchall(
            "SELECT * FROM plan_events WHERE ts >= ? ORDER BY ts", (since.isoformat(),)
        )
        return [dict(r) for r in rows]
