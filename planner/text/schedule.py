"""Job schedules as the owner types them: "08:30", "sun 18:00", "mon,thu 09:00" (MSK); "HH:MM" as a time; the
weekly classes of the setting `classes` (features/schedule turns them into events, the settings rule checks them)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import time
from typing import Any

from planner.text.dates import WEEKDAY_KEYS, WEEKDAY_SHORT

log = logging.getLogger(__name__)

_DAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}


def parse_schedule(spec: str) -> dict[str, Any]:
    """'08:30' -> daily; 'sun 18:00' / 'mon,thu 09:00' -> on those weekdays."""
    if not spec.isascii():  # «٠٩:٠٠»: int() reads other digits, the stored text would stay theirs
        raise ValueError(f"bad schedule {spec!r}")
    parts = spec.strip().lower().split()
    if len(parts) == 1:
        days, hhmm = None, parts[0]
    elif len(parts) == 2:
        days, hhmm = parts
        if not set(days.split(",")) <= _DAYS:
            raise ValueError(f"bad weekdays in {spec!r}")
    else:
        raise ValueError(f"bad schedule {spec!r}")
    hour, minute = (int(x) for x in hhmm.split(":"))
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError(f"bad time in {spec!r}")
    kwargs: dict[str, Any] = {"hour": hour, "minute": minute}
    if days:
        kwargs["day_of_week"] = days
    return kwargs



def hhmm(value: object) -> time:
    """"15:30" -> time(15, 30); ValueError for anything else."""
    h, m = str(value).strip().split(":")
    return time(int(h), int(m))


@dataclass(frozen=True)
class ClassSlot:
    key: str
    title: str
    day: int  # 0 = Monday
    start: time
    end: time
    weekly: bool

    def label(self) -> str:
        return f"{self.title} · {WEEKDAY_SHORT[self.day]} {self.start:%H:%M}–{self.end:%H:%M}"


def parse_classes(raw: Any) -> list[ClassSlot]:
    slots = []
    for entry in raw or []:
        try:
            slots.append(ClassSlot(
                key=str(entry["key"]), title=str(entry["title"]), day=WEEKDAY_KEYS.index(entry["day"]),
                start=hhmm(entry["start"]), end=hhmm(entry["end"]), weekly=entry.get("every", "week") == "week",
            ))
        except (KeyError, ValueError, TypeError):
            log.warning("skipping an invalid entry in setting classes")
    return slots
