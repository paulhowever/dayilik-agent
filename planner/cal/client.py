"""Calendar port: iCloud over CalDAV (app-specific password) and an in-memory fake."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Protocol
from zoneinfo import ZoneInfo

import recurring_ical_events
from icalendar import Calendar

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CalEvent:
    uid: str
    summary: str
    start: datetime
    end: datetime
    all_day: bool


class CalendarPort(Protocol):
    async def put(self, uid: str, ics: str) -> None: ...

    async def delete(self, uid: str) -> None: ...

    async def events_between(self, start: datetime, end: datetime) -> list[CalEvent]: ...


def _as_dt(value: date | datetime, tz: ZoneInfo) -> tuple[datetime, bool]:
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=tz)).astimezone(tz), False
    return datetime.combine(value, time(), tzinfo=tz), True


def expand_events(calendars: list[Calendar], start: datetime, end: datetime, tz: ZoneInfo) -> list[CalEvent]:
    events: list[CalEvent] = []
    for cal in calendars:
        for comp in recurring_ical_events.of(cal).between(start, end):
            s, all_day = _as_dt(comp.decoded("dtstart"), tz)
            e_raw = comp.decoded("dtend") if "dtend" in comp else comp.decoded("dtstart")
            e, _ = _as_dt(e_raw, tz)
            events.append(CalEvent(str(comp.get("uid")), str(comp.get("summary", "")), s, e, all_day))
    events.sort(key=lambda ev: (ev.start, ev.summary))
    return events


class FakeCalendar:
    """In-memory calendar for tests and for running without iCloud credentials."""

    def __init__(self, tz: str | ZoneInfo = "Europe/Moscow") -> None:
        self.tz = tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz)
        self.events: dict[str, str] = {}
        self.fail = False

    async def put(self, uid: str, ics: str) -> None:
        if self.fail:
            raise ConnectionError("calendar unavailable")
        self.events[uid] = ics

    async def delete(self, uid: str) -> None:
        if self.fail:
            raise ConnectionError("calendar unavailable")
        self.events.pop(uid, None)

    async def events_between(self, start: datetime, end: datetime) -> list[CalEvent]:
        cals = [Calendar.from_ical(ics) for ics in self.events.values()]
        return expand_events(cals, start, end, self.tz)


class CalDAVCalendar:
    """Blocking caldav calls run in a worker thread; the calendar is found or created on first use."""

    def __init__(self, url: str, username: str, password: str, name: str, tz: str | ZoneInfo) -> None:
        self.url = url
        self.username = username
        self.password = password
        self.name = name
        self.tz = tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz)
        self._calendar = None
        self._lock = asyncio.Lock()

    def _get_calendar(self):  # noqa: ANN202 - caldav types are dynamic
        if self._calendar is not None:
            return self._calendar
        import caldav

        client = caldav.DAVClient(url=self.url, username=self.username, password=self.password)
        principal = client.principal()
        for cal in principal.calendars():
            if cal.get_display_name() == self.name:
                self._calendar = cal
                break
        else:
            log.info("creating calendar %s", self.name)
            self._calendar = principal.make_calendar(name=self.name)
        return self._calendar

    def _put_sync(self, uid: str, ics: str) -> None:
        from caldav.lib.error import NotFoundError

        cal = self._get_calendar()
        try:
            event = cal.get_event_by_uid(uid)
        except NotFoundError:
            cal.add_event(ics)
            return
        event.data = ics
        event.save()

    def _delete_sync(self, uid: str) -> None:
        from caldav.lib.error import NotFoundError

        try:
            self._get_calendar().get_event_by_uid(uid).delete()
        except NotFoundError:
            pass

    def _between_sync(self, start: datetime, end: datetime) -> list[CalEvent]:
        found = self._get_calendar().search(start=start, end=end, event=True, expand=False)
        cals = [Calendar.from_ical(obj.data) for obj in found]
        return expand_events(cals, start, end, self.tz)

    async def put(self, uid: str, ics: str) -> None:
        async with self._lock:
            await asyncio.to_thread(self._put_sync, uid, ics)

    async def delete(self, uid: str) -> None:
        async with self._lock:
            await asyncio.to_thread(self._delete_sync, uid)

    async def events_between(self, start: datetime, end: datetime) -> list[CalEvent]:
        async with self._lock:
            return await asyncio.to_thread(self._between_sync, start, end)
