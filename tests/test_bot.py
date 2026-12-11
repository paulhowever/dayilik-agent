"""aiogram layer: access control, message conversion, topic learning, schedules, dispatcher wiring."""

from datetime import datetime, timezone

import pytest
from aiogram.types import Chat, ForumTopicCreated, Message, MessageEntity, MessageOriginChannel, User

from planner.bot.convert import resolve_topic, to_incoming
from planner.bot.middleware import is_allowed
from planner.config import Settings
from planner.scheduler import parse_schedule
from tests.fakes import CHAT, OWNER, make_env, test_bot

FORUM = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")


def _settings(**kw):
    return Settings(_env_file=None, **kw)


@pytest.mark.parametrize(
    ("settings_kw", "user_id", "chat_id", "chat_type", "text", "allowed"),
    [
        ({}, 5, 7, "supergroup", "/whoami", True),  # setup mode: /whoami only
        ({}, 5, 7, "supergroup", "лаба", False),
        ({"owner_id": OWNER}, OWNER, 7, "supergroup", "/whoami", True),  # chat not configured yet
        ({"owner_id": OWNER}, OWNER, 7, "supergroup", "лаба", False),
        ({"owner_id": OWNER, "planner_chat_id": CHAT}, OWNER, CHAT, "supergroup", "лаба", True),
        ({"owner_id": OWNER, "planner_chat_id": CHAT}, 99, CHAT, "supergroup", "лаба", False),  # stranger
        ({"owner_id": OWNER, "planner_chat_id": CHAT}, OWNER, -100777, "supergroup", "лаба", False),  # other chat
        # the owner learns a new chat's id (the groupmates' chat before GROUP_CHAT_ID is set); nobody else does
        ({"owner_id": OWNER, "planner_chat_id": CHAT}, OWNER, -100777, "supergroup", "/whoami", True),
        ({"owner_id": OWNER, "planner_chat_id": CHAT}, 99, -100777, "supergroup", "/whoami", False),
        # the groupmates' chat: anyone there (only the group's gate router answers)
        ({"owner_id": OWNER, "planner_chat_id": CHAT, "group_chat_id": -100777}, 99, -100777, "supergroup", "сдал",
         True),
        ({"owner_id": OWNER, "planner_chat_id": CHAT, "group_chat_id": -100777}, 99, -100888, "supergroup", "сдал",
         False),
        ({"owner_id": OWNER, "planner_chat_id": CHAT}, OWNER, OWNER, "private", "/settings", True),
        ({"owner_id": OWNER, "planner_chat_id": CHAT}, None, CHAT, "supergroup", None, False),
    ],
)
def test_access_rules(settings_kw, user_id, chat_id, chat_type, text, allowed):
    assert is_allowed(_settings(**settings_kw), user_id=user_id, chat_id=chat_id, chat_type=chat_type,
                      text=text, group_open=True) is allowed


def test_the_groupmates_chat_is_closed_without_the_group_gate():
    settings = _settings(owner_id=OWNER, planner_chat_id=CHAT, group_chat_id=-100777)
    for user_id in (99, OWNER):
        assert not is_allowed(settings, user_id=user_id, chat_id=-100777, chat_type="supergroup", text="сдал")


def _message(**kw):
    base = dict(
        message_id=5, date=datetime(2026, 10, 16, 8, 0, tzinfo=timezone.utc), chat=FORUM,
        from_user=User(id=OWNER, is_bot=False, first_name="P"),
    )
    base.update(kw)
    return Message(**base)


def test_to_incoming_strikethrough_forward_and_thread(clock):
    topic_root = _message(message_id=20, forum_topic_created=ForumTopicCreated(name="itmo (study)", icon_color=0))
    msg = _message(
        text="🔥 лаба\nдз", entities=[MessageEntity(type="strikethrough", offset=8, length=2)],
        message_thread_id=20, is_topic_message=True, reply_to_message=topic_root,
        forward_origin=MessageOriginChannel(type="channel", date=datetime(2026, 10, 1, tzinfo=timezone.utc),
                                            chat=Chat(id=-100555, type="channel", title="ИТМО"), message_id=1),
    )
    inc = to_incoming(msg, topic="itmo", tz=clock.tz)
    assert inc.thread_id == 20 and inc.struck == [(7, 9)]
    assert inc.forward_from == "ИТМО" and inc.kind == "forward"
    assert inc.reply_to_msg_id is None  # the topic root is not a real reply
    assert inc.date.hour == 11  # UTC 08:00 -> MSK 11:00


def test_general_reply_has_no_thread(clock):
    original = _message(message_id=3, text="x")
    msg = _message(text="отмена", reply_to_message=original, message_thread_id=3, is_topic_message=False)
    inc = to_incoming(msg, topic=None, tz=clock.tz)
    assert inc.thread_id is None and inc.reply_to_msg_id == 3


async def test_topic_learned_from_service_reply(db, clock):
    env = await make_env(db, clock)
    root = _message(message_id=90, forum_topic_created=ForumTopicCreated(name="eng", icon_color=0))
    msg = _message(text="слова", message_thread_id=90, is_topic_message=True, reply_to_message=root)
    assert await resolve_topic(env.ctx, msg) == "eng"
    # a manual binding is not overridden by later service data
    await env.ctx.topics.upsert(90, "me")
    assert await resolve_topic(env.ctx, msg) == "me"


def test_parse_schedule():
    assert parse_schedule("08:30") == {"hour": 8, "minute": 30}
    assert parse_schedule("sun 18:00") == {"hour": 18, "minute": 0, "day_of_week": "sun"}
    assert parse_schedule("mon,thu 09:00")["day_of_week"] == "mon,thu"
    with pytest.raises(ValueError):
        parse_schedule("someday 25:00")


@pytest.mark.nonprod(plan_source="pin")
async def test_dispatcher_feeds_owner_text_and_drops_strangers(db, clock):
    from aiogram.types import Update

    from planner.bot.dispatcher import build_dispatcher

    env = await make_env(db, clock)
    dp = build_dispatcher(env.ctx)
    bot = test_bot()

    stranger = _message(message_id=7, text="чужое", from_user=User(id=99, is_bot=False, first_name="X"))
    await dp.feed_update(bot, Update(update_id=1, message=stranger))
    assert await env.ctx.items.by_source(CHAT, 7) == []

    owner = _message(message_id=8, text="лаба / дз", message_thread_id=10, is_topic_message=True)
    await dp.feed_update(bot, Update(update_id=2, message=owner))
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 8)] == ["лаба", "дз"]

    edited = _message(message_id=8, text="лаба", message_thread_id=10, is_topic_message=True,
                      edit_date=int(datetime(2026, 10, 16, 9, 0, tzinfo=timezone.utc).timestamp()))
    await dp.feed_update(bot, Update(update_id=3, edited_message=edited))
    statuses = {i.title: i.status.value for i in await env.ctx.items.by_source(CHAT, 8)}
    assert statuses == {"лаба": "active", "дз": "done"}  # a line gone from a pinned plan is done
    await bot.session.close()


def test_app_wiring_imports():
    from planner import app  # noqa: F401
    from planner.bot import handlers_cards, handlers_core, handlers_messages

    assert handlers_core.build_router().name == "core-commands"
    assert handlers_core.build_router() is not handlers_core.build_router()  # one per dispatcher
    assert handlers_cards.build_router() and handlers_messages.build_router()


async def test_topic_in_the_private_chat_never_rebinds_general(db, clock):
    from aiogram.types import Update

    from planner.bot.dispatcher import build_dispatcher
    from tests.tg_session import recording_bot

    env = await make_env(db, clock)
    dp = build_dispatcher(env.ctx)
    bot, session = recording_bot()
    msg = _message(text="/topic itmo", chat=Chat(id=OWNER, type="private"))
    await dp.feed_update(bot, Update(update_id=1, message=msg))
    assert await env.ctx.topics.role_for(None) == "general"
    (reply,) = session.sends()
    assert "топик" in reply.text and "привязан" not in reply.text
