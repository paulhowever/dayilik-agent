"""How a guard is declared, recorded and, in a measurement only, switched off (see planner/guards/__init__.py)."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from typing import Concatenate


@dataclass(frozen=True)
class Guard:
    name: str
    purpose: str  # the first line of its docstring
    saves: str  # the example after «Saves:» in it


REGISTRY: dict[str, Guard] = {}
# Both per task: a measurement that runs without a guard never touches a message handled at the same time.
_OFF: ContextVar[frozenset[str]] = ContextVar("guards_off", default=frozenset())
_FIRED: ContextVar[tuple[list[str], ...]] = ContextVar("guards_fired", default=())
# (name, what the guard was given, what it gave back), for a trace in memory (services/trace)
Change = tuple[str, tuple[object, ...], object]
_CHANGED: ContextVar[list[Change] | None] = ContextVar("guards_changed", default=None)


def _register(check: Callable[..., object]) -> str:
    purpose, _, saves = (inspect.getdoc(check) or "").partition("Saves:")
    name = check.__name__
    assert name not in REGISTRY, name
    REGISTRY[name] = Guard(name, " ".join(purpose.split()), " ".join(saves.split()))
    return name


def _fired(name: str, given: tuple[object, ...], back: object) -> None:
    for names in _FIRED.get():
        names.append(name)
    if (changed := _CHANGED.get()) is not None:
        changed.append((name, given, back))


def corrects[T, **P](check: Callable[Concatenate[T, P], T]) -> Callable[Concatenate[T, P], T]:
    """The guard takes the model's value first and returns the one to use; it fired when they differ. Off: the
    model's value."""
    name = _register(check)

    @wraps(check)
    def guard(value: T, /, *args: P.args, **kwargs: P.kwargs) -> T:
        if name in _OFF.get():
            return value
        right = check(value, *args, **kwargs)
        if right != value:
            _fired(name, (value, *args), right)
        return right
    return guard


def refuses[**P](check: Callable[P, bool]) -> Callable[P, bool]:
    """The guard says whether what the model gave is refused; it fired when it is. Off: nothing is."""
    name = _register(check)

    @wraps(check)
    def guard(*args: P.args, **kwargs: P.kwargs) -> bool:
        if name in _OFF.get() or not check(*args, **kwargs):
            return False
        _fired(name, args, True)
        return True
    return guard


@contextmanager
def recording() -> Iterator[list[str]]:
    """Inside: the names of the guards that fired, in order, one for each time. Names only, never his text."""
    fired: list[str] = []
    token = _FIRED.set((*_FIRED.get(), fired))
    try:
        yield fired
    finally:
        _FIRED.reset(token)


@contextmanager
def changes() -> Iterator[list[Change]]:
    """Inside: every guard that fired, with what it was given and what it gave back. His text is in it: for memory
    only, never a log or a table."""
    changed: list[Change] = []
    token = _CHANGED.set(changed)
    try:
        yield changed
    finally:
        _CHANGED.reset(token)


@contextmanager
def off(*names: str) -> Iterator[None]:
    """Inside: these guards let the model's answer through. For tests and measurements: no setting and no variable
    of the environment leads here, and nothing in planner/ may call it (tests/test_guards.py)."""
    if unknown := set(names) - set(REGISTRY):
        raise KeyError(f"no such guard: {sorted(unknown)}")
    token = _OFF.set(_OFF.get() | frozenset(names))
    try:
        yield
    finally:
        _OFF.reset(token)
