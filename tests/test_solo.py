"""Solo mode: an empty PLANNER_CHAT_ID means the owner lives in his private
chat with the bot, the way a guest does: news, answers, the morning and /settings all come there."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from aiogram.types import Chat, Message, Update, User

from planner.bot.dispatcher import build_dispatcher, install_session_middlewares
from planner.bot.middleware import is_allowed
from planner.config import Settings
from planner.context import build_context
from planner.tg import BotMessenger
from tests.fakes import OWNER, FakeCalendar, ScriptedLLM
from tests.tg_session import recording_bot

STRANGER = 777


def solo_settings(**kw) -> Settings:
    return Settings(_env_file=None, owner_id=OWNER, bot_token="x", **kw)


@pytest.fixture
async def solo(db, clock, tmp_path):
    from planner.features.proactive import ProactiveFeature

    settings = solo_settings(data_dir=str(tmp_path))
    bot, session = recording_bot()
    ctx = await build_context(settings, tg=BotMessenger(bot, settings.planner_chat_id or settings.owner_id),
                              llm=ScriptedLLM(db, clock), calendar_port=FakeCalendar(), clock=clock,
                              features=[ProactiveFeature()], db=db)
    install_session_middlewares(bot, ctx)
    e = type("E", (), {})()
    e.ctx, e.bot, e.session, e.llm, e.dp, e.n = ctx, bot, session, ctx.llm, build_dispatcher(ctx), 0
    yield e
    await bot.session.close()


async def dm(e, text: str, *, user: int = OWNER) -> None:
    e.n += 1
    msg = Message(message_id=100 + e.n, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC),
                  chat=Chat(id=user, type="private"), from_user=User(id=user, is_bot=False, first_name="A"),
                  text=text)
    await e.dp.feed_update(e.bot, Update(update_id=e.n, message=msg))


def test_the_owner_is_let_in_his_private_chat_without_a_group():
    s = solo_settings()
    assert not s.setup_mode
    assert is_allowed(s, user_id=OWNER, chat_id=OWNER, chat_type="private", text="лаба до пт")
    assert is_allowed(s, user_id=OWNER, chat_id=-100555, chat_type="supergroup", text="/whoami")
    assert not is_allowed(s, user_id=OWNER, chat_id=-100555, chat_type="supergroup", text="лаба")
    assert not is_allowed(s, user_id=STRANGER, chat_id=STRANGER, chat_type="private", text="лаба")


async def test_news_in_his_private_chat_goes_into_the_plan_with_a_receipt_there(solo):
    from tests.test_capture import news

    solo.llm.responses["assistant"] = news(topic="summary", lines="сдать лабу до 20.10")
    await dm(solo, "надо сдать лабу до 20.10")
    assert "сдать лабу" in " ".join(i.title for i in await solo.ctx.items.open_items())
    sent = solo.session.sends()
    assert sent and all(m.chat_id == OWNER for m in sent)


async def test_settings_and_the_morning_come_to_his_private_chat(solo):
    from planner.features.proactive.morning import run_morning

    await dm(solo, "/settings push_limit")
    assert "push_limit" in solo.session.sends()[-1].text
    await run_morning(solo.ctx)
    assert solo.session.sends() and all(m.chat_id == OWNER for m in solo.session.sends())


async def test_check_setup_calls_an_empty_group_solo_mode_not_a_problem(monkeypatch):
    from aiogram import Bot
    from aiogram.types import User as TgUser

    from scripts.check_setup import OK, WARN, check_telegram

    async def get_me(self):
        return TgUser(id=5, is_bot=True, first_name="b", username="planner_bot", can_read_all_group_messages=False)

    monkeypatch.setattr(Bot, "get_me", get_me)
    results = await check_telegram(Settings(_env_file=None, bot_token="123:x", owner_id=OWNER))
    assert [(r.status, r.text) for r in results] == [
        (OK, "бот @planner_bot"), (OK, "соло-режим: PLANNER_CHAT_ID пуст, всё — в личке с ботом")]
    first = await check_telegram(Settings(_env_file=None, bot_token="123:x"))
    assert first[-1].status == WARN and "/whoami" in first[-1].text
    assert any("privacy mode" in r.text for r in first)  # a group may still come: the check is not skipped


async def test_without_a_group_the_plan_is_never_the_board_and_the_week_draft_comes(solo):
    """plan_source board, but solo there are no summary and itmo posts: the pinned-plan paths run, the
    weekly draft included."""
    from planner.features.proactive.weekly import run_weekly
    from planner.models import Item, ItemStatus, ItemType
    from planner.services import plan_input

    await solo.ctx.kv.set("plan_source", "board")  # the default of an instance without the owner pack, a guest
    assert await plan_input.board(solo.ctx) is False
    await solo.ctx.items.insert(Item(type=ItemType.TASK, title="сдать лабу", topic="summary", status=ItemStatus.ACTIVE,
                                     start_at=datetime(2026, 10, 17, 9, 0, tzinfo=UTC)))
    first, second = await run_weekly(solo.ctx)
    assert first is not None and second is not None


# --- the deadline message is remembered under the chat it went to ----------------------------------------------

async def press_dm(e, data: str, *, under: int, user: int = OWNER) -> None:
    from aiogram.types import CallbackQuery

    e.n += 1
    shown = Message(message_id=under, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=Chat(id=user, type="private"),
                    from_user=User(id=1, is_bot=True, first_name="planner"), text="⏰")
    query = CallbackQuery(id=str(e.n), from_user=User(id=user, is_bot=False, first_name="A"), chat_instance="c",
                          message=shown, data=data)
    await e.dp.feed_update(e.bot, Update(update_id=e.n, callback_query=query))


async def test_deadline_buttons_solo(solo):
    """Without a planner group the prompt was saved under chat 0, the press looked it up under his private chat:
    the message was not refreshed and a second tap advanced the stage again."""
    from datetime import timedelta

    from planner.features.proactive import store
    from planner.features.proactive.deadlines import run_deadlines
    from planner.models import Item, ItemStatus, ItemType

    ctx = solo.ctx
    today = ctx.clock.now().replace(hour=0, minute=0, second=0, microsecond=0)
    lab = await ctx.items.insert(Item(type=ItemType.DEADLINE, title="лаба 2", topic="itmo", stage="do",
                                      status=ItemStatus.ACTIVE, start_at=today + timedelta(days=1), all_day=True))
    msg_id = await run_deadlines(ctx)
    assert msg_id is not None
    (sent,) = solo.session.sends()
    assert sent.chat_id == OWNER
    assert await store.load_prompt(ctx.db, OWNER, msg_id) is not None  # kept under the chat it went to
    assert await store.load_prompt(ctx.db, 0, msg_id) is None

    edits = len(solo.session.named("EditMessageText"))
    await press_dm(solo, f"p:done:{lab.id}", under=msg_id)
    refreshed = solo.session.named("EditMessageText")[edits:]
    assert [(m.chat_id, m.message_id) for m in refreshed] == [(OWNER, msg_id)]  # the message shows the answer
    assert "дальше: задефать" in refreshed[0].text
    assert (await ctx.items.get(lab.id)).stage == "defend"

    await press_dm(solo, f"p:done:{lab.id}", under=msg_id)  # the second tap changes nothing
    assert [m.text for m in solo.session.named("AnswerCallbackQuery")] == ["Стадия: задефать", "Уже отмечено"]
    assert (await ctx.items.get(lab.id)).stage == "defend"
    assert len(solo.session.named("EditMessageText")) == edits + 1
