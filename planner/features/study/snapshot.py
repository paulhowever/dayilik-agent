"""The study layer as another person sees it: exactly what the groupmates' chat shows, and nothing
else of the owner's.

StudyLayer is plain data, a snapshot: the classes of the next SUBJECT_DAYS days (my.itmo without group_hide,
pairs.lessons_of), the open study work (what the groupmates may see, shared_items) and what tells those
classes' subjects: the abbreviations of the owner's glossary that read out to one of them and their words (the group's
slang: nothing else of his glossary), the teachers in the classes. It holds no context,
base or repository, so a person's context, which gets the same object (planner/context.py SHARED_EXTRAS), can
reach nothing of the owner's through it. The owner's group feature fills it: after start, and within REFRESH
seconds of an item change or a new day, and every STALE seconds (refresh_job).
"""

from __future__ import annotations

import copy
import time
from datetime import date, timedelta
from typing import TYPE_CHECKING

from planner.features.study import pairs
from planner.features.study.lines import shared_items
from planner.services import subjects

if TYPE_CHECKING:
    from planner.context import AppContext
    from planner.models import Item

STUDY_LAYER = "study_layer"
SUBJECT_DAYS = 14  # the days the snapshot covers: /pairs неделя, the morning and the subjects offered to hide
REFRESH = 60  # seconds: the job's interval; it reads the base when an item changed, the day did or STALE passed
STALE = 600  # seconds: settings (group_hide) change no item, so the snapshot is read anew at least this often


class StudyLayer:
    def __init__(self) -> None:
        self._days: dict[date, list[Item]] = {}
        self._work: list[Item] = []
        self._slang: dict[str, str] = {}
        self._still: frozenset[str] = frozenset()  # slang from a source's other names: names, never moves
        self._words: dict[str, list[str]] = {}
        self._sheets: list[str] = []  # the subjects of the sign-up sheets flagged for the chat (no links, no urls)
        self.dirty = True  # an item changed since the last snapshot (group feature's on_item_event)
        self.day: date | None = None  # the first day of the snapshot
        self.at = 0.0  # time.monotonic() of the last refresh

    def ready(self, today: date) -> bool:
        """Filled today: an empty or a day-old snapshot is «no layer», never «no classes»."""
        return self.day == today

    async def lessons(self, day: date) -> list[Item]:
        return copy.deepcopy(self._days.get(day, []))  # copies: one person's code never changes another's view

    async def work(self) -> list[Item]:
        return copy.deepcopy(self._work)

    async def subjects(self) -> list[str]:
        """The class names of the snapshot's two weeks, for «скрыть» (sorted, each once)."""
        names = {" ".join(i.title.split()) for found in self._days.values() for i in found}
        return sorted(names, key=str.lower)

    def names(self) -> list[str]:
        """The subjects of the snapshot's classes, without their kind (subjects.name_of), sorted."""
        return sorted({subjects.name_of(i.title) for found in self._days.values() for i in found}, key=str.lower)

    def slang(self) -> dict[str, str]:
        return dict(self._slang)

    def still(self) -> frozenset[str]:
        """The slang a source's other names gave («сайт» of a course site): it names a subject inside itmo, it moves no
        line of summary there (GlossaryRepo.moving)."""
        return self._still

    def words(self) -> dict[str, list[str]]:
        return {name: list(found) for name, found in self._words.items()}

    def sheets(self) -> list[str]:
        return list(self._sheets)

    def teachers(self) -> dict[str, list[str]]:
        """The teachers of the snapshot's classes (meta.teacher) and the subjects each teaches."""
        out: dict[str, set[str]] = {}
        for found in self._days.values():
            for i in found:
                if name := " ".join(str(i.meta.get("teacher") or "").split()):
                    out.setdefault(name, set()).add(subjects.name_of(i.title))
        return {name: sorted(taught, key=str.lower) for name, taught in out.items()}

    def classes(self) -> dict[date, list[str]]:
        """The subjects with a class each day of the snapshot, the first class first."""
        return {day: list(dict.fromkeys(subjects.name_of(i.title) for i in found)) for day, found in self._days.items()}

    def _set(self, first: date, days: dict[date, list[Item]], work: list[Item], slang: dict[str, str],
             words: dict[str, list[str]], still: frozenset[str] = frozenset()) -> None:
        self._days, self._work, self.day, self.at = days, work, first, time.monotonic()
        self._slang, self._words, self._still = slang, words, still


async def refresh(ctx: AppContext) -> None:
    """The owner's context fills the snapshot from his base."""
    layer = ctx.extras.get(STUDY_LAYER)
    if not isinstance(layer, StudyLayer):
        return
    layer.dirty = False  # first: a change while it reads marks it again for the next run
    today = ctx.clock.today()
    days = await pairs.lessons_between(ctx, today, today + timedelta(days=SUBJECT_DAYS))
    names = {" ".join(subjects.name_of(i.title).lower().split()): subjects.name_of(i.title)
             for found in days.values() for i in found}
    slang = {short: names[key] for short, full in (await ctx.glossary.all()).items()
             if (key := " ".join(full.lower().split())) in names}
    words = {name: found for name, found in (await subjects.words(ctx)).items() if name in names.values()}
    moving = await ctx.glossary.moving()
    still = frozenset(k for k in slang if k not in moving)
    layer._set(today, days, await shared_items(ctx), slang, words, still)  # the module's own writer
    kept = await ctx.kv.get("watch_subjects") or {}
    layer._sheets = [str(kept.get(str(u)) or "без предмета") for u in await ctx.kv.get("watch_group") or []]


async def refresh_job(ctx: AppContext) -> None:
    layer = ctx.extras.get(STUDY_LAYER)
    if isinstance(layer, StudyLayer) and (layer.dirty or layer.day != ctx.clock.today()
                                          or time.monotonic() - layer.at > STALE):
        await refresh(ctx)
