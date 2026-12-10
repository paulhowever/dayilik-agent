"""Item -> VEVENT. Deadlines are all-day events with reminders (CalDAV Reminders are unreliable)."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from icalendar import Alarm, Calendar, Event
from icalendar.prop import vDuration, vRecur

from planner.models import Item, ItemStatus, ItemType
from planner.text import importance

DEADLINE_ALARMS = ("-PT15H", "PT9H")  # 09:00 the day before and 09:00 on the day (from all-day midnight)
EVENT_ALARMS = ("-PT30M",)
PRIORITY = {importance.HIGH: 1, importance.LOW: 9}  # RFC 5545: 1 highest, 9 lowest; an ordinary deed has none


def event_uid(item: Item) -> str:
    return f"{item.uid}@planner-bot"


def is_all_day(item: Item) -> bool:
    return item.all_day or item.type in (ItemType.DEADLINE, ItemType.TASK)


def _alarms(item: Item) -> tuple[str, ...]:
    if item.status != ItemStatus.ACTIVE:
        return ()
    if "alarms" in item.meta:
        return tuple(item.meta["alarms"])
    if item.type == ItemType.DEADLINE:
        return DEADLINE_ALARMS
    if item.type == ItemType.EVENT and not item.all_day:
        return EVENT_ALARMS
    return ()


def summary_for(item: Item) -> str:
    title = item.title
    if item.type == ItemType.DEADLINE and not item.all_day and item.start_at is not None:
        title = f"{title} (до {item.start_at:%H:%M})"
    return f"✓ {title}" if item.status == ItemStatus.DONE else title


def build_event(item: Item, *, description: str, now: datetime) -> Event:
    """The item's VEVENT alone: one per CalDAV object (build_ics), many in a person's feed (cal/feed.py)."""
    if item.start_at is None:
        raise ValueError("an item without a date has no calendar event")
    ev = Event()
    ev.add("uid", item.calendar_uid or event_uid(item))
    ev.add("dtstamp", now)
    ev.add("summary", summary_for(item))
    if description:
        ev.add("description", description)
    level = item.meta.get(importance.KEY)
    if isinstance(level, str) and level in PRIORITY:  # a broken meta value is no level, not a failed sync
        ev.add("priority", PRIORITY[level])
    if is_all_day(item):
        first = item.start_at.date()
        last = (item.end_at or item.start_at).date()
        ev.add("dtstart", first)
        ev.add("dtend", max(last, first) + timedelta(days=1))
    else:
        ev.add("dtstart", item.start_at)
        end = item.end_at if item.end_at and item.end_at > item.start_at else item.start_at + timedelta(hours=1)
        ev.add("dtend", end)
    if item.meta.get("rrule"):
        ev.add("rrule", vRecur.from_ical(item.meta["rrule"]))
        skipped = sorted(date.fromisoformat(d) for d in item.meta.get("skip") or [])  # one occurrence cancelled
        if skipped:
            ev.add("exdate", skipped if is_all_day(item) else
                   [datetime.combine(d, item.start_at.timetz()) for d in skipped])
    for trigger in _alarms(item):
        alarm = Alarm()
        alarm.add("action", "DISPLAY")
        alarm.add("description", summary_for(item))
        alarm.add("trigger", vDuration.from_ical(trigger))
        ev.add_component(alarm)
    return ev


def build_ics(item: Item, *, description: str, now: datetime) -> str:
    cal = Calendar()
    cal.add("prodid", "-//planner-bot//RU")
    cal.add("version", "2.0")
    cal.add_component(build_event(item, description=description, now=now))
    cal.add_missing_timezones()
    return cal.to_ical().decode("utf-8")
