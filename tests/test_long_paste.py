"""A long text pasted into a notes topic (it, work, me) is one note: never a task at the time it was sent.

In a letter («… for 3.5 years …») «3.5» can read as 3 May and send the text to the model, which may give it the
message's own date and time and split the prose into items: a task «today» and notes that repeat each other."""

import pytest

from planner.models import ItemType
from planner.topics import NOTE_ROLES
from planner.text.dates import has_explicit_date
from planner.text.segment import segment_message
from tests.fakes import default_parse_item, make_env, make_msg

LETTER = """Dear Museum Team,

My name is Alex, and I have led tours for 3.5 years, mostly for school groups. I have worked at a lighthouse, a \
railway depot and a small botanical garden, and I write the leaflets for my routes.

At the lighthouse I wrote the evening route and trained two new guides. At the depot I repaired the audio guides and \
kept the timetable of the school visits.

I speak three languages, I can fix a projector, and I am not afraid of a queue.

I would welcome the opportunity to talk about how I could help with your spring exhibition.

Best regards,
Alex"""

# What a model may answer to such a letter: the message's day and minute, a task, rephrased notes and repeated openings.
_TODAY, _SENT = "2026-10-16", "11:00"
MODEL_ANSWER = [
    {"type": "task", "date": _TODAY, "start_time": _SENT, "confidence": 1.0},
    {"type": "note", "title": "Dear Museum Team, My name is Alex and I am a great guide", "date": _TODAY,
     "start_time": _SENT, "confidence": 1.0},
    {"type": "note", "title": "Lighthouse: the evening route, two new guides", "date": _TODAY,
     "start_time": _SENT, "confidence": 1.0},
    {"type": "note", "title": "Depot: audio guides, the timetable of visits", "date": _TODAY, "start_time": _SENT,
     "confidence": 1.0},
    {"type": "note", "title": "Dear Museum Team, My name is Alex and I am a great guide", "date": _TODAY,
     "start_time": _SENT, "confidence": 1.0},
]


@pytest.fixture
async def env(db, clock, tmp_path):
    return await make_env(db, clock, data_dir=str(tmp_path))


@pytest.mark.parametrize("text", ["3.5 years of experience", "стаж 2.5 года", "1.5 часа на дорогу", "x 2.5x"])
def test_a_decimal_with_a_unit_is_not_a_date(text):
    assert not has_explicit_date(text)


def test_real_dates_still_count():
    assert has_explicit_date("сдать до 9.11") and has_explicit_date("кр 3.5")


def _parsed(env, text, topic, answer):
    msg = make_msg(text, msg_id=7, thread_id=95, topic=topic)
    segs = segment_message(text, [], whole=topic in NOTE_ROLES)
    data = {"items": [{**default_parse_item(s.idx, s.text), **a} for s in segs for a in answer], "skipped": []}
    return env.ctx.parser.to_drafts(data, msg, segs)


@pytest.mark.parametrize("topic", ["it", "work", "me"])
async def test_the_model_never_dates_an_undated_note_or_splits_it(env, topic):
    """Even when the text reaches the model, code keeps an undated notes-topic segment one undated note."""
    (draft,) = _parsed(env, LETTER, topic, MODEL_ANSWER)
    assert draft.item.type == ItemType.NOTE and draft.item.start_at is None and draft.item.end_at is None
    assert draft.item.title == LETTER[:200]


async def test_a_dated_line_in_a_notes_topic_still_gets_its_date(env):
    (draft,) = _parsed(env, "созвон в ср 15:00", "work",
                       [{"type": "event", "date": "2026-10-21", "start_time": "15:00"}])
    assert draft.item.type == ItemType.EVENT and draft.item.start_at.isoformat() == "2026-10-21T15:00:00+03:00"


async def test_the_sending_time_never_becomes_the_items_time(env):
    """A plan line without a time: the minute the message was sent is not its time."""
    (draft,) = _parsed(env, "позвонить в банк сегодня", "summary", [{"date": _TODAY, "start_time": _SENT}])
    assert draft.item.start_at is not None and draft.item.all_day


async def test_a_letter_with_a_when_word_is_still_one_undated_note(env):
    letter = LETTER.replace("I would welcome", "Буду рад созвону. I would welcome")
    (draft,) = _parsed(env, letter, "it", MODEL_ANSWER)
    assert draft.item.type == ItemType.NOTE and draft.item.start_at is None


async def test_a_note_topic_line_for_today_keeps_today(env):
    (draft,) = _parsed(env, "созвон сегодня", "work", [{"type": "event", "date": _TODAY}])
    assert draft.item.type == ItemType.EVENT and draft.item.start_at is not None


async def test_the_same_title_on_two_days_is_two_items(env):
    drafts = _parsed(env, "лаба в пн и в ср", "summary",
                     [{"title": "лаба", "date": "2026-10-19"}, {"title": "лаба", "date": "2026-10-21"}])
    assert len(drafts) == 2


async def test_one_segment_never_gives_the_same_title_twice(env):
    drafts = _parsed(env, "купить хлеб и молоко", "summary",
                     [{"title": "купить хлеб"}, {"title": "купить хлеб"}, {"title": "молоко"}])
    assert [d.item.title for d in drafts] == ["купить хлеб", "молоко"]
