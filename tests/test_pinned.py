"""The pinned plan is read at start and daily; the bot never pins anything itself."""

import pytest
from datetime import datetime, timezone

from aiogram.types import Chat, Message, User

from planner.services.pinned import sync_pinned
from tests.fakes import CHAT, OWNER, make_env

PLAN = "12 ноября нормативы\n\nВТОРНИК (тренировка)\nсправка - занести"


def pinned(text: str, user_id: int = OWNER, edit: int | None = None, thread: int | None = 10) -> Message:
    kw = {"message_thread_id": thread, "is_topic_message": True} if thread is not None else {}
    return Message(message_id=77, date=datetime(2026, 9, 24, 12, 0, tzinfo=timezone.utc),
                   chat=Chat(id=CHAT, type="supergroup", is_forum=True), text=text, edit_date=edit,
                   from_user=User(id=user_id, is_bot=False, first_name="P"), **kw)


@pytest.mark.nonprod(plan_source="pin")
async def test_pinned_plan_is_read_once_without_duplicates(db, clock):
    env = await make_env(db, clock)
    env.tg.pinned_message = pinned(PLAN)
    assert await sync_pinned(env.ctx)
    first = await env.ctx.items.by_source(CHAT, 77)
    assert sorted(i.title for i in first) == ["12 ноября нормативы", "справка - занести", "тренировка"]
    assert await sync_pinned(env.ctx)  # next morning, nothing changed
    assert len(await env.ctx.items.by_source(CHAT, 77)) == 3
    env.tg.pinned_message = pinned(PLAN.replace("справка - занести", "справка - занести\nкупить скотч"),
                                   edit=int(datetime(2026, 10, 25, 12, tzinfo=timezone.utc).timestamp()))
    await sync_pinned(env.ctx)
    titles = [i.title for i in await env.ctx.items.by_source(CHAT, 77)]
    assert len(titles) == 4 and "купить скотч" in titles


async def test_someone_elses_pin_is_ignored(db, clock):
    env = await make_env(db, clock)
    env.tg.pinned_message = pinned(PLAN, user_id=12345)
    assert not await sync_pinned(env.ctx)
    assert await env.ctx.items.by_source(CHAT, 77) == []


async def test_the_bot_never_pins_in_the_owner_s_group(db, clock):
    """No pins from the bot in the owner's group. The port pins only for the board of a guest or a solo owner."""
    from planner.features.board import service

    env = await make_env(db, clock)
    assert not await service.pins(env.ctx)



async def test_a_pin_in_general_is_not_the_plan(db, clock):
    env = await make_env(db, clock)
    env.tg.pinned_message = pinned(PLAN, thread=None)
    assert not await sync_pinned(env.ctx)
    assert env.llm.calls == [] and env.tg.copies == []


async def test_a_pinned_glossary_is_announced_only_when_it_changes(db, clock):
    env = await make_env(db, clock)
    env.tg.pinned_message = pinned("мат = математика\nфиз = физика", thread=20)
    await sync_pinned(env.ctx)
    first = len(env.tg.sent)
    await sync_pinned(env.ctx)  # a restart re-reads it
    assert len(env.tg.sent) == first


def test_a_task_line_with_an_equals_sign_is_not_a_glossary():
    from planner.text.glossary import is_glossary_message, parse_glossary

    assert parse_glossary("дз = задачи 1-5 до пт") == {}
    assert not is_glossary_message("дз = задачи 1-5 до пт")
    assert is_glossary_message("мат = математика\nфиз = физика")
