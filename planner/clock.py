"""Timezone-aware clock that tests can freeze."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo


class Clock:
    def __init__(self, tz: str | ZoneInfo = "Europe/Moscow") -> None:
        self.tz = tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz)

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def today(self) -> date:
        return self.now().date()

    def local(self, dt: datetime) -> datetime:
        """Convert any aware datetime to the service timezone."""
        return dt.astimezone(self.tz)


class FixedClock(Clock):
    def __init__(self, now: datetime, tz: str | ZoneInfo = "Europe/Moscow") -> None:
        super().__init__(tz)
        self._now = now if now.tzinfo else now.replace(tzinfo=self.tz)

    def now(self) -> datetime:
        return self._now

    def set(self, now: datetime) -> None:
        self._now = now if now.tzinfo else now.replace(tzinfo=self.tz)
