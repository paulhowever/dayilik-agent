"""The guards: the model proposes, the code decides.

A guard overrules an answer of the model that is well formed and wrong: a day he never named, a deed only claimed.
Each is a function here with one line of purpose and an example it saves; REGISTRY lists them all. `recording()`
tells a caller which fired on a message. `off()` lets a test or a measurement see the answer without one; in the
bot every guard is always on.

Not here, and with no switch: checks of the answer's form (a broken date, an unknown field) and of what the model
may touch at all (another person's topics, a link that is not his), each where the answer is
read or carried out. A guard reads values, never the context: what needs the plan is
looked up by the caller.
"""

from planner.guards.chat import (
    WITH_NEWS, hedged_deed, kept_fact, news_of_a_move, news_twin, note_in_his_words, second_request, skipped_line,
)
from planner.guards.claims import claims_deed, unlike_the_plan
from planner.guards.parse import (
    header_day, item_twice, last_year, lost_line, piece_of_a_deed, raw_deadline, sending_time, title_in_his_words,
    type_he_said, unnamed_today, week_is_no_day, writing_day,
)
from planner.guards.registry import REGISTRY, Change, Guard, changes, off, recording

__all__ = [
    "REGISTRY", "WITH_NEWS", "Change", "Guard", "changes", "claims_deed", "header_day", "hedged_deed", "item_twice",
    "kept_fact", "last_year", "lost_line", "news_of_a_move", "news_twin", "note_in_his_words", "off",
    "piece_of_a_deed", "raw_deadline", "recording", "second_request", "sending_time", "skipped_line",
    "title_in_his_words", "type_he_said", "unlike_the_plan", "unnamed_today", "week_is_no_day", "writing_day",
]
