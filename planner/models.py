"""Domain types shared by the core and the features."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields, replace
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


class ItemType(StrEnum):
    EVENT = "event"
    DEADLINE = "deadline"
    TASK = "task"
    NOTE = "note"


class ItemStatus(StrEnum):
    PROPOSED = "proposed"
    ACTIVE = "active"
    DONE = "done"
    DROPPED = "dropped"


class Stage(StrEnum):
    """Study task stages: сделать -> задефать -> залить."""

    DO = "do"
    DEFEND = "defend"
    UPLOAD = "upload"


class MessageKind(StrEnum):
    TEXT = "text"
    VOICE = "voice"
    VIDEO_NOTE = "video_note"
    PHOTO = "photo"
    DOC = "doc"
    FORWARD = "forward"


class PlanEventKind(StrEnum):
    """plan_events.kind (CHECK in schema.sql)."""

    DAY_CLOSED = "day_closed"
    ROLLED_OVER = "rolled_over"
    DROPPED = "dropped"
    TRAINING_DONE = "training_done"
    STAGE_CHANGED = "stage_changed"


class Actor(StrEnum):

    USER = "user"
    BOT = "bot"


STAGE_LABELS = {Stage.DO: "сделать", Stage.DEFEND: "задефать", Stage.UPLOAD: "залить"}


def stage_label(stage: str) -> str:
    """The label of a stored stage value; an unknown one is shown as it is."""
    try:
        return STAGE_LABELS[Stage(stage)]
    except ValueError:
        return stage


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@dataclass
class Item:
    type: ItemType
    title: str
    status: ItemStatus = ItemStatus.PROPOSED
    topic: str | None = None
    subject: str | None = None
    stage: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    all_day: bool = False
    source_chat_id: int | None = None
    source_msg_id: int | None = None
    source_thread_id: int | None = None
    source_line_hash: str | None = None
    calendar_uid: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    id: int | None = None
    uid: str = field(default_factory=lambda: uuid4().hex)
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def category(self) -> str:
        """Auto-add statistics are kept per topic and type."""
        return f"{self.topic or 'none'}:{self.type.value}"

    @property
    def is_open(self) -> bool:
        return self.status in (ItemStatus.PROPOSED, ItemStatus.ACTIVE)

    def copy(self, **changes: Any) -> Item:
        changes["meta"] = dict(changes.get("meta", self.meta))
        return replace(self, **changes)

    def in_tz(self, tz: Any) -> Item:
        """Same item with datetimes in the service timezone (DB rows carry a fixed +03:00 offset)."""
        return self.copy(
            start_at=self.start_at.astimezone(tz) if self.start_at else None,
            end_at=self.end_at.astimezone(tz) if self.end_at else None,
            created_at=self.created_at.astimezone(tz) if self.created_at else None,
            updated_at=self.updated_at.astimezone(tz) if self.updated_at else None,
        )

    def snapshot(self) -> dict[str, Any]:
        """JSON-serializable state used by the journal."""
        data: dict[str, Any] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if isinstance(value, datetime):
                value = value.isoformat()
            elif isinstance(value, StrEnum):
                value = value.value
            data[f.name] = value
        return data

    @classmethod
    def from_snapshot(cls, data: dict[str, Any]) -> Item:
        return cls(
            id=data.get("id"),
            uid=data["uid"],
            type=ItemType(data["type"]),
            title=data["title"],
            status=ItemStatus(data["status"]),
            topic=data.get("topic"),
            subject=data.get("subject"),
            stage=data.get("stage"),
            start_at=_dt(data.get("start_at")),
            end_at=_dt(data.get("end_at")),
            all_day=bool(data.get("all_day")),
            source_chat_id=data.get("source_chat_id"),
            source_msg_id=data.get("source_msg_id"),
            source_thread_id=data.get("source_thread_id"),
            source_line_hash=data.get("source_line_hash"),
            calendar_uid=data.get("calendar_uid"),
            meta=dict(data.get("meta") or {}),
            created_at=_dt(data.get("created_at")),
            updated_at=_dt(data.get("updated_at")),
        )

    @classmethod
    def from_row(cls, row: Any) -> Item:
        data = dict(row)
        data["meta"] = json.loads(data.get("meta") or "{}")
        return cls.from_snapshot(data)

    def to_row(self) -> dict[str, Any]:
        return {
            "uid": self.uid,
            "type": self.type.value,
            "title": self.title,
            "topic": self.topic,
            "subject": self.subject,
            "stage": self.stage,
            "start_at": _iso(self.start_at),
            "end_at": _iso(self.end_at),
            "all_day": int(self.all_day),
            "status": self.status.value,
            "source_chat_id": self.source_chat_id,
            "source_msg_id": self.source_msg_id,
            "source_thread_id": self.source_thread_id,
            "source_line_hash": self.source_line_hash,
            "calendar_uid": self.calendar_uid,
            "meta": json.dumps(self.meta, ensure_ascii=False, sort_keys=True),
        }


@dataclass
class IncomingMessage:
    """A Telegram message reduced to what the planner needs (no aiogram types past the handler)."""

    chat_id: int
    msg_id: int
    thread_id: int | None
    date: datetime
    text: str
    kind: str = "text"
    edited_date: datetime | None = None
    struck: list[tuple[int, int]] = field(default_factory=list)
    forward_from: str | None = None
    topic: str | None = None
    reply_to_msg_id: int | None = None
    transcript: str | None = None
    file_name: str | None = None

    @property
    def when(self) -> datetime:
        """Moment the current version of the text was written."""
        return self.edited_date or self.date
