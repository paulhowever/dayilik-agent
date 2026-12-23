"""The guards of the chat model's answer: the action, the news to record and the words around them."""

from __future__ import annotations

from planner.guards.registry import corrects, refuses
from planner.text.deeds import deed_for_a_day, is_plain_note

WITH_NEWS = frozenset({"done", "drop", "skip"})


@refuses
def kept_fact(action: object | None, asked: object | None) -> bool:
    return action is None and asked is not None


@refuses
def second_request(kind: str) -> bool:
    return kind not in WITH_NEWS


@refuses
def news_of_a_move(moved: object | None) -> bool:
    return moved is not None


@refuses
def news_twin(twins: str) -> bool:
    return bool(twins)


@corrects
def hedged_deed(mode: str, said: str) -> str:
    return "yes" if mode == "maybe" and deed_for_a_day(said) else mode


@refuses
def note_in_his_words(said: str, lines: str) -> bool:
    """A real note keeps his whole message, not the model's line of it; fires on every such note.

    Saves: a long idea for the it topic cut down to «идея: бот»."""
    return is_plain_note(said, lines)
