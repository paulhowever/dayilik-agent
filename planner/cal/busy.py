"""The calendar «Занятость»: a «Занят» block, with no title or note, for every timed event of the owner's day.

The owner shares it publicly himself (iPhone: Календарь → ⓘ у «Занятость» → Публичный календарь), so others see
when he is busy and nothing else. In it: classes (my.itmo, the fixed ones, the focus block, English), trainings and
interviews. Never: all-day items (tasks, deadlines), the private topics (me, docs, it, work apart from interviews,
fam…), football (sport). Hidden my.itmo lessons are dropped from the plan, so their blocks go too.
"""

from __future__ import annotations

from datetime import datetime

from planner.cal.ical import build_ics, is_all_day
from planner.models import Item, ItemStatus, ItemType

BUSY_CALENDAR = "Занятость"
BUSY_TITLE = "Занят"
BUSY_TOPICS = frozenset({"itmo", "eng", "gym"})  # classes, the focus block and English (itmo), trainings (gym)


def busy_uid(item: Item) -> str:
    return f"{item.uid}@planner-busy"


def is_interview(item: Item) -> bool:
    return item.topic == "work" and (bool(item.meta.get("vacancy_id")) or item.title.lower().startswith("собес"))


def wants_busy(item: Item) -> bool:
    """Called for items that already want an event (sync.wants_event)."""
    if item.type != ItemType.EVENT or is_all_day(item):
        return False
    return item.topic in BUSY_TOPICS or is_interview(item)


def build_busy_ics(item: Item, *, now: datetime) -> str:
    """The same time (and series) as the item; title «Занят», no note, no alarms, nothing from the item's meta."""
    block = Item(type=ItemType.EVENT, title=BUSY_TITLE, status=ItemStatus.ACTIVE, start_at=item.start_at,
                 end_at=item.end_at, calendar_uid=busy_uid(item), uid=item.uid,
                 meta={"alarms": [], **({"rrule": item.meta["rrule"], "skip": item.meta.get("skip") or []}
                                        if item.meta.get("rrule") else {})})
    return build_ics(block, description="", now=now)
