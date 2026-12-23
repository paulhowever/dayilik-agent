"""The bot reads only summary, itmo, the feed, «бот» and rhythm. A message in it, work, me, gym
or fam is not read at all: no items, no notes, no model call, no reaction, not even stored. Items already filed
there stay, and «бот» news can still be filed there (capture reads «бот», not the topic)."""

import pytest

from planner.features.media import MediaFeature
from planner.features.media.files import FileRef
from planner.models import Item, ItemStatus, ItemType
from planner.topics import UNREAD_ROLES
from tests.fakes import CHAT, make_env, make_msg

THREADS = {"it": 95, "work": 60, "me": 40, "gym": 50, "fam": 70}


class FakeTranscriber:
    def __init__(self) -> None:
        self.calls = 0

    async def transcribe(self, data: bytes, *, kind: str) -> str:
        self.calls += 1
        return "созвон в ср 15:00"


@pytest.fixture
async def env(db, clock, tmp_path):
    tr = FakeTranscriber()
    feature = MediaFeature(transcriber=tr)
    e = await make_env(db, clock, features=[feature], data_dir=str(tmp_path))
    await e.ctx.topics.upsert(95, "it")
    e.tr, e.feature = tr, feature
    return e


def test_the_unread_topics_are_the_owners_list():
    assert UNREAD_ROLES == {"it", "work", "me", "gym", "fam"}


@pytest.mark.parametrize("role", sorted(THREADS))
async def test_a_message_there_makes_nothing(env, role):
    msg = make_msg("созвон в ср 15:00, купить хлеб", msg_id=1166, thread_id=THREADS[role], topic=role)
    assert await env.ctx.intake.handle_message(msg) == []
    assert await env.ctx.items.by_source(CHAT, 1166) == []
    assert env.llm.calls == [] and env.tg.sent == [] and env.tg.reactions == []
    assert await env.ctx.messages.get(CHAT, 1166) is None


async def test_an_edit_there_makes_nothing(env):
    await env.ctx.intake.handle_edit(make_msg("лаба до пт", msg_id=7, thread_id=95, topic="it"))
    assert await env.ctx.items.by_source(CHAT, 7) == [] and env.llm.calls == []


async def test_a_voice_there_is_not_even_transcribed(env):
    env.tg.files["v"] = b"OggS"
    await env.feature.handle(env.ctx, make_msg("", msg_id=8, thread_id=60, topic="work", kind="voice"),
                             FileRef("v", "voice", 1_000))
    assert env.tr.calls == 0 and await env.ctx.items.by_source(CHAT, 8) == [] and env.llm.calls == []


async def test_a_photo_there_never_reaches_the_model(env):
    env.tg.files["p"] = b"\xff\xd8\xff"
    await env.feature.handle(env.ctx, make_msg("расписание", msg_id=9, thread_id=50, topic="gym", kind="photo"),
                             FileRef("p", "photo", 1_000))
    assert env.llm.calls == [] and await env.ctx.items.by_source(CHAT, 9) == []


async def test_items_already_there_stay(env):
    old = await env.ctx.items.insert(Item(type=ItemType.NOTE, title="идея", status=ItemStatus.ACTIVE, topic="it"))
    await env.ctx.intake.handle_message(make_msg("ещё идея", msg_id=10, thread_id=95, topic="it"))
    assert (await env.ctx.items.get(old.id)).status == ItemStatus.ACTIVE


async def test_the_plan_topics_are_still_read(env):
    (item,) = await env.ctx.intake.handle_message(make_msg("купить хлеб", msg_id=11, topic="summary"))
    assert item.title == "купить хлеб"


# the rule is a white list — summary, itmo, rhythm and the chats; anything else is not read.

async def test_general_is_not_read(env):
    msg = make_msg("купить хлеб завтра", msg_id=1201, thread_id=None, topic="general")
    assert await env.ctx.intake.handle_message(msg) == []
    assert env.llm.calls == [] and await env.ctx.messages.get(CHAT, 1201) is None


async def test_a_custom_named_gym_topic_is_not_read(env):
    """A gym topic named «Зал» gets role «зал» (no alias), not gym."""
    await env.ctx.topics.upsert(4343, "Зал")
    role = await env.ctx.topics.role_for(4343)
    assert await env.ctx.intake.handle_message(make_msg("жим 80 завтра", msg_id=1202, thread_id=4343,
                                                        topic=role)) == []
    assert env.llm.calls == []


async def test_an_unlearned_topic_is_not_read(env):
    """A thread the bot never learned (role None), e.g. a topic made before the bot joined."""
    msg = make_msg("жим 80 завтра", msg_id=1203, thread_id=4242, topic=None)
    assert await env.ctx.intake.handle_message(msg) == []
    await env.ctx.intake.handle_edit(make_msg("жим 85 завтра", msg_id=1204, thread_id=4242, topic=None,
                                              edited=msg.date))
    assert env.llm.calls == [] and await env.ctx.items.by_source(CHAT, 1203) == []


async def test_the_read_topics_are_still_read(env):
    for n, role in enumerate(("summary", "itmo", "rhythm")):
        await env.ctx.intake.handle_message(make_msg("купить хлеб завтра", msg_id=1210 + n, topic=role))
        assert await env.ctx.messages.get(CHAT, 1210 + n) is not None, role
