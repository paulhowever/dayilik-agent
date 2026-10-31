
from __future__ import annotations

from typing import Any

_DAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}


def parse_schedule(spec: str) -> dict[str, Any]:
    """'08:30' -> daily; 'sun 18:00' / 'mon,thu 09:00' -> on those weekdays."""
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

