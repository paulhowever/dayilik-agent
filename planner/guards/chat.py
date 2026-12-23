"""The guards of the chat model's answer: the action, the news to record and the words around them."""

from __future__ import annotations

from collections.abc import Collection

from planner.guards.registry import corrects, refuses
from planner.text.deeds import deed_for_a_day, is_plain_note

# The model gave an action and news in one message: the action is proposed, the news is not recorded — said by code
# «закрой X и добавь Y»: after done, drop and skip the news is recorded too
WITH_NEWS = frozenset({"done", "drop", "skip"})


@refuses
def kept_fact(action: object | None, asked: object | None) -> bool:
    """«запомни …» with no action from the model is kept by code. asked: chat_actions.remember_asked.

    Saves: «запомни, что меня зовут …» answered with prose, the fact lost."""
    return action is None and asked is not None


@refuses
def second_request(kind: str) -> bool:
    """One intent a message: news beside a move, a setting or a fact is not recorded, and he is told so.

    Saves: «перенеси клк на пт и купить хлеб»: both at once, of which one had its «Да»."""
    return kind not in WITH_NEWS


@refuses
def news_of_a_move(moved: object | None) -> bool:
    """News that an item of the plan moved is that item's move, not a new one. moved: chat_actions.moved_news.

    Saves: «клк перенесли» recorded as an undated twin of the test in the plan."""
    return moved is not None


@refuses
def news_twin(twins: str) -> bool:
    """News that only repeats the deed the action names is not recorded. twins: its lines, matched by the caller.

    Saves: «закрой дз по матану», closed and at once written into the plan anew."""
    return bool(twins)


@refuses
def skipped_line(lines: Collection[str]) -> bool:
    """A line the chat model gave to record and the parse skipped is named under the receipt. lines: those with no item.

    Saves: «купить гуашь и сварить варенье» with a receipt for the first alone."""
    return bool(lines)


@corrects
def hedged_deed(mode: str, said: str) -> str:
    """The model's «maybe» on a plain deed for a named day is a yes.

    Saves: «сегодня полить цветы», asked about instead of recorded."""
    return "yes" if mode == "maybe" and deed_for_a_day(said) else mode


@refuses
def note_in_his_words(said: str, lines: str) -> bool:
    """A real note keeps his whole message, not the model's line of it; fires on every such note.

    Saves: a long idea for the it topic cut down to «идея: бот»."""
    return is_plain_note(said, lines)
