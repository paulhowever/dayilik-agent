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

# Seconds per HTTP request. A hung iCloud must not hold the lock and a worker thread forever; asyncio.wait_for
# around to_thread would not help: the thread keeps running, only without the lock.
TIMEOUT = 20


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

    def __init__(self, tz: str | ZoneInfo = "Europe/Moscow", read: tuple[str | None, ...] = (None, "Спорт", "Пары"),
                 ) -> None:
        self.tz = tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz)
        self.read = read  # calendars events_between sees, like CalDAVCalendar's name + extra
        self.events: dict[str, str] = {}
        self.calendar_of: dict[str, str | None] = {}
        self.fail = False
        self.calls: list[tuple[str, str]] = []  # (put|delete, uid), failed calls included

    async def put(self, uid: str, ics: str, calendar: str | None = None) -> None:
        self.calls.append(("put", uid))
        if self.fail:
            raise ConnectionError("calendar unavailable")
        self.events[uid] = ics
        self.calendar_of[uid] = calendar

    async def delete(self, uid: str, calendar: str | None = None) -> None:
        self.calls.append(("delete", uid))
        if self.fail:
            raise ConnectionError("calendar unavailable")
        self.events.pop(uid, None)
        self.calendar_of.pop(uid, None)

    async def events_between(self, start: datetime, end: datetime) -> list[CalEvent]:
        cals = [Calendar.from_ical(ics) for uid, ics in self.events.items() if self.calendar_of.get(uid) in self.read]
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

    def _dav_client(self):  # caldav is dynamic
        """caldav 3 talks through niquests, which tries HTTP/3 (QUIC over UDP) with iCloud. From the server its
        datagrams fail with OSError 90 «Message too long», and any call may die with ConnectionError (items
        stay in calendar_pending). Plain HTTPS over TCP works: the session is one without HTTP/3."""
        import caldav
        import niquests

        client = caldav.DAVClient(url=self.url, username=self.username, password=self.password, timeout=TIMEOUT)
        client.session.close()
        client.session = niquests.Session(disable_http3=True)
        return client

    def _get_calendar(self, name: str | None = None, create: bool = True):  # caldav is dynamic
        name = name or self.name
        if name in self._calendars:
            return self._calendars[name]

        if self._principal is None:
            self._principal = self._dav_client().principal()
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
    def _event_at(cal, uid: str, data: str | None = None):  # caldav types are dynamic
        """The event at its own address <calendar>/<uid>.ics. iCloud answers 412 to a search by UID, so we
        never search: the address is derived from the UID and PUT / DELETE go straight to it."""
        from urllib.parse import quote

        import caldav

        return caldav.Event(client=cal.client, url=cal.url.join(quote(uid, safe="@") + ".ics"), parent=cal, data=data)

    def _forget(self, name: str | None, exc: Exception) -> None:
        """A calendar deleted on the phone answers 404/410: drop the cached object, the next call finds or
        creates it again instead of failing forever."""
        from caldav.lib.error import NotFoundError

        if isinstance(exc, NotFoundError) or "410" in str(exc):
            self._calendars.pop(name or self.name, None)

    def _put_sync(self, uid: str, ics: str, calendar: str | None = None) -> None:
        cal = self._get_calendar(calendar)
        try:
            self._event_at(cal, uid, ics).save()
        except Exception as exc:
            self._forget(calendar, exc)
            raise

    def _delete_sync(self, uid: str, calendar: str | None = None) -> None:
        from caldav.lib.error import NotFoundError

        cal = self._get_calendar(calendar, create=False)  # a delete never makes a calendar
        if cal is None:
            return  # the whole calendar is gone: nothing to delete
        try:
            self._event_at(cal, uid).delete()
        except NotFoundError:
            pass  # the event (or its whole calendar) is gone already

    def _between_sync(self, start: datetime, end: datetime) -> list[CalEvent]:
        cals: list[Calendar] = []
        for name in (self.name, *self.extra):
            calendar = self._get_calendar(name, create=name == self.name)
            if calendar is None:
                continue
            try:
                found = calendar.search(start=start, end=end, event=True, expand=False)
            except Exception as exc:
                self._forget(name, exc)
                raise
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
