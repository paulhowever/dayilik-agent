"""An "aggregate" request may only carry numbers, booleans and identifier-like labels.

The rhythm reports promise to send counts, not the plan's text; any personal text is rejected in code before
a request is built (the request then goes through the same chain as text).
"""

from __future__ import annotations

import re
from typing import Any

_IDENT_RE = re.compile(r"[a-z0-9_:\-.]{1,40}")


class AggregateViolation(ValueError):
    """Payload contains something other than aggregates. The message never includes the offending text."""


_LONG_DIGITS_RE = re.compile(r"\d{5,}")  # card, phone and account fragments are never aggregates
_MAX_NUMBER = 1e9


def assert_aggregate_only(payload: Any, path: str = "$") -> None:
    if payload is None or isinstance(payload, bool):
        return
    if isinstance(payload, (int, float)):
        if abs(payload) >= _MAX_NUMBER:
            raise AggregateViolation(f"number too large to be an aggregate at {path}")
        return
    if isinstance(payload, str):
        if _IDENT_RE.fullmatch(payload) and not _LONG_DIGITS_RE.search(payload):
            return
        raise AggregateViolation(f"free-text string at {path}")
    if isinstance(payload, dict):
        for key, value in payload.items():
            if not isinstance(key, str) or not _IDENT_RE.fullmatch(key):
                raise AggregateViolation(f"non-identifier key at {path}")
            assert_aggregate_only(value, f"{path}.{key}")
        return
    if isinstance(payload, (list, tuple)):
        for i, value in enumerate(payload):
            assert_aggregate_only(value, f"{path}[{i}]")
        return
    raise AggregateViolation(f"unsupported type {type(payload).__name__} at {path}")


def collect_numbers(payload: Any) -> set[float]:
    """All numeric values in an aggregate payload (used to verify LLM-stated numbers)."""
    found: set[float] = set()
    if isinstance(payload, bool) or payload is None:
        return found
    if isinstance(payload, (int, float)):
        found.add(float(payload))
    elif isinstance(payload, dict):
        for value in payload.values():
            found |= collect_numbers(value)
    elif isinstance(payload, (list, tuple)):
        for value in payload:
            found |= collect_numbers(value)
    return found
