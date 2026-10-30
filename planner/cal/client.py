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
    """`calendar` names a secondary calendar (item.meta["calendar"], e.g. «Спорт»); None = the main one."""

    async def put(self, uid: str, ics: str, calendar: str | None = None) -> None: ...

    async def delete(self, uid: str, calendar: str | None = None) -> None: ...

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
        self.calendar_of: dict[str, str | None] = {}
        self.fail = False

    async def put(self, uid: str, ics: str, calendar: str | None = None) -> None:
        if self.fail:
            raise ConnectionError("calendar unavailable")
        self.events[uid] = ics
        self.calendar_of[uid] = calendar

    async def delete(self, uid: str, calendar: str | None = None) -> None:
        if self.fail:
            raise ConnectionError("calendar unavailable")
        self.events.pop(uid, None)

    async def events_between(self, start: datetime, end: datetime) -> list[CalEvent]:
        cals = [Calendar.from_ical(ics) for ics in self.events.values()]
        return expand_events(cals, start, end, self.tz)


class CalDAVCalendar:
    """Blocking caldav calls run in a worker thread; the calendar is found or created on first use."""

    def __init__(self, url: str, username: str, password: str, name: str, tz: str | ZoneInfo,
                 extra: tuple[str, ...] = ("Спорт", "Пары")) -> None:
        self.url = url
        self.username = username
        self.password = password
        self.name = name
        self.extra = extra  # secondary calendars read for the morning plan when they exist
        self.tz = tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz)
        self._calendars: dict[str, object] = {}
        self._principal = None
        self._lock = asyncio.Lock()

    def _get_calendar(self, name: str | None = None, create: bool = True):  # noqa: ANN202 - caldav is dynamic
        name = name or self.name
        if name in self._calendars:
            return self._calendars[name]
        import caldav

        if self._principal is None:
            self._principal = caldav.DAVClient(url=self.url, username=self.username,
                                               password=self.password).principal()
        for cal in self._principal.calendars():
            if cal.get_display_name() == name:
                self._calendars[name] = cal
                return cal
        if not create:
            return None
        log.info("creating calendar %s", name)
        self._calendars[name] = self._principal.make_calendar(name=name)
        return self._calendars[name]

    @staticmethod
    def _event_at(cal, uid: str, data: str | None = None):  # noqa: ANN001, ANN205 - caldav types are dynamic
        """The event at its own address <calendar>/<uid>.ics. iCloud answers 412 to a search by UID, so we
        never search: the address is derived from the UID and PUT / DELETE go straight to it."""
        from urllib.parse import quote

        import caldav

        return caldav.Event(client=cal.client, url=cal.url.join(quote(uid, safe="@") + ".ics"), parent=cal, data=data)

    def _put_sync(self, uid: str, ics: str, calendar: str | None = None) -> None:
        self._event_at(self._get_calendar(calendar), uid, ics).save()

    def _delete_sync(self, uid: str, calendar: str | None = None) -> None:
        from caldav.lib.error import NotFoundError

        try:
            self._event_at(self._get_calendar(calendar), uid).delete()
        except NotFoundError:
            pass

    def _between_sync(self, start: datetime, end: datetime) -> list[CalEvent]:
        cals: list[Calendar] = []
        for name in (self.name, *self.extra):
            calendar = self._get_calendar(name, create=name == self.name)
            if calendar is None:
                continue
            found = calendar.search(start=start, end=end, event=True, expand=False)
            cals += [Calendar.from_ical(obj.data) for obj in found]
        return expand_events(cals, start, end, self.tz)

    async def put(self, uid: str, ics: str, calendar: str | None = None) -> None:
        async with self._lock:
            await asyncio.to_thread(self._put_sync, uid, ics, calendar)

    async def delete(self, uid: str, calendar: str | None = None) -> None:
        async with self._lock:
            await asyncio.to_thread(self._delete_sync, uid, calendar)

    async def events_between(self, start: datetime, end: datetime) -> list[CalEvent]:
        async with self._lock:
            return await asyncio.to_thread(self._between_sync, start, end)
