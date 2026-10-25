"""Line-by-line diff of two segmentations of the same message (edit handling)."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from planner.text.segment import Segment, normalize

SIMILARITY = 0.55


@dataclass
class SegmentDiff:
    unchanged: list[tuple[Segment, Segment]] = field(default_factory=list)
    changed: list[tuple[Segment, Segment]] = field(default_factory=list)  # same line, new text or day
    added: list[Segment] = field(default_factory=list)
    removed: list[Segment] = field(default_factory=list)
    closed: list[tuple[Segment, Segment]] = field(default_factory=list)  # newly struck through
    reopened: list[tuple[Segment, Segment]] = field(default_factory=list)  # strikethrough removed

    @property
    def is_empty(self) -> bool:
        return not (self.changed or self.added or self.removed or self.closed or self.reopened)


_INT_RE = re.compile(r"(?<![\d.:])\d+(?![\d.:])")


def _numbers_conflict(a: Segment, b: Segment) -> bool:
    """'лаба 3' -> 'лаба 4' is another item (old one done, new one added); times and dates may change."""
    na, nb = set(_INT_RE.findall(a.text)), set(_INT_RE.findall(b.text))
    return bool(na and nb) and not (na <= nb or nb <= na)


def _ratio(a: Segment, b: Segment) -> float:
    return SequenceMatcher(None, normalize(a.text), normalize(b.text)).ratio()


def _route(diff: SegmentDiff, old: Segment, new: Segment, same: bool) -> None:
    if new.struck and not old.struck:
        diff.closed.append((old, new))
    elif old.struck and not new.struck:
        diff.reopened.append((old, new))
    elif same:
        diff.unchanged.append((old, new))
    else:
        diff.changed.append((old, new))


def diff_segments(old: list[Segment], new: list[Segment], threshold: float = SIMILARITY) -> SegmentDiff:
    diff = SegmentDiff()
    by_hash: dict[str, list[Segment]] = defaultdict(list)
    for seg in old:
        by_hash[seg.hash].append(seg)

    rest_new: list[Segment] = []
    for seg in new:
        bucket = by_hash.get(seg.hash)
        if bucket:
            _route(diff, bucket.pop(0), seg, same=True)
        else:
            rest_new.append(seg)
    rest_old = [s for bucket in by_hash.values() for s in bucket]

    candidates = []
    for o in rest_old:
        for n in rest_new:
            if o.heading != n.heading or _numbers_conflict(o, n):
                continue
            r = _ratio(o, n)
            if r >= threshold:
                candidates.append((r, -abs(o.idx - n.idx), o.idx, n.idx, o, n))
    candidates.sort(reverse=True, key=lambda c: c[:4])
    used_old: set[int] = set()
    used_new: set[int] = set()
    for _, _, oi, ni, o, n in candidates:
        if oi in used_old or ni in used_new:
            continue
        used_old.add(oi)
        used_new.add(ni)
        _route(diff, o, n, same=False)

    diff.removed = [o for o in rest_old if o.idx not in used_old]
    diff.added = [n for n in rest_new if n.idx not in used_new]
    return diff
