"""A handler that fails: the log, and one short line to the owner in «бот» (never in the groupmates' chat)."""

import logging
from datetime import UTC, datetime, timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Chat, ErrorEvent, Message, Update, User

from planner.bot.errors import error_text
from planner.features.base import Feature
from tests.fakes import BOT_THREAD, CHAT, OWNER, live_env

FORUM = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")
GROUP = -1009990001
GROUPMATES = Chat(id=GROUP, type="supergroup", title="группа")


class Broken(Feature):
    name = "broken"

    def router(self) -> Router:
        router = Router(name="broken")

        @router.message(Command("boom"))
        async def boom(message: Message) -> None:
            raise RuntimeError("the owner's text must not reach the line")

        @router.message(Command("quiet"))
        async def quiet(message: Message) -> None:
            return None

        @router.callback_query(F.data == "boom")
        async def boom_button(query: CallbackQuery) -> None:
            raise KeyError("x")

        return router

    def gate_router(self) -> Router:
        router = Router(name="broken-gate")
        router.message.filter(F.chat.id == GROUP)

        @router.message()
        async def boom(message: Message) -> None:
            raise ValueError("a groupmate's text")

        return router


def _msg(n: int, text: str, chat: Chat = FORUM, user: int = OWNER) -> Message:
    extra = {"message_thread_id": BOT_THREAD, "is_topic_message": True} if chat is FORUM else {}
    return Message(message_id=n, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=chat,
                   from_user=User(id=user, is_bot=False, first_name="P"), text=text, **extra)


def _lines(env) -> list[tuple[int, int | None, str]]:
    return [(m.chat_id, m.message_thread_id, m.text) for m in env.session.calls
            if type(m).__name__ == "SendMessage" and m.text.startswith("⚠️")]


async def test_a_failed_handler_tells_the_owner_once_an_hour_per_type(db, clock):
    env = await live_env(db, clock, features=[Broken()])
    await env.dp.feed_update(env.bot, Update(update_id=1, message=_msg(1, "/boom")))
    await env.dp.feed_update(env.bot, Update(update_id=2, message=_msg(2, "/boom")))
    assert _lines(env) == [(CHAT, BOT_THREAD, error_text("RuntimeError"))]
    assert "the owner's text" not in error_text("RuntimeError")
    clock.set(clock.now() + timedelta(hours=1))
    await env.dp.feed_update(env.bot, Update(update_id=3, message=_msg(3, "/boom")))
    assert len(_lines(env)) == 2
    await env.bot.session.close()


async def test_a_failed_button_is_answered_and_reported(db, clock):
    env = await live_env(db, clock, features=[Broken()])
    query = CallbackQuery(id="q1", from_user=User(id=OWNER, is_bot=False, first_name="P"), chat_instance="c",
                          data="boom", message=_msg(5, "карточка"))
    await env.dp.feed_update(env.bot, Update(update_id=1, callback_query=query))
    assert any(type(m).__name__ == "AnswerCallbackQuery" for m in env.session.calls)
    assert _lines(env) == [(CHAT, BOT_THREAD, error_text("KeyError"))]
    await env.bot.session.close()


async def test_a_failure_in_the_group_chat_is_reported_to_the_owner_not_there(db, clock):
    env = await live_env(db, clock, features=[Broken()], group_chat_id=GROUP)
    await env.dp.feed_update(env.bot, Update(update_id=1, message=_msg(7, "сдал лабу", chat=GROUPMATES, user=501)))
    assert _lines(env) == [(CHAT, BOT_THREAD, error_text("ValueError"))]
    assert not [m for m in env.session.calls if getattr(m, "chat_id", None) == GROUP]
    await env.bot.session.close()


async def test_usage_commands_buttons_and_errors_are_noted(db, clock):
    env = await live_env(db, clock, features=[Broken()])
    await env.dp.feed_update(env.bot, Update(update_id=1, message=_msg(1, "/boom")))
    await env.dp.feed_update(env.bot, Update(update_id=2, message=_msg(2, "/quiet now")))
    query = CallbackQuery(id="q1", from_user=User(id=OWNER, is_bot=False, first_name="P"), chat_instance="c",
                          data="boom", message=_msg(5, "карточка"))
    await env.dp.feed_update(env.bot, Update(update_id=4, callback_query=query))
    rows = await env.ctx.db.fetchall("SELECT kind, key FROM usage_events ORDER BY id")
    assert [(r["kind"], r["key"]) for r in rows] == [
        ("command", "boom"), ("error", "runtimeerror_command"), ("command", "quiet"), ("button", "boom"),
        ("error", "keyerror_boom")]
    await env.bot.session.close()


def test_usage_a_command_name_has_neither_the_bot_nor_the_arguments():
    from planner.bot.usage import command_name

    assert command_name("/dd@planner_bot 5") == "dd"
    assert command_name("/pairs стата в чт") == "pairs"
    assert command_name("привет /dd") is None and command_name(None) is None and command_name("/") is None


async def test_usage_nothing_from_ignored_topics_and_only_study_commands_from_the_group(db, clock):
    env = await live_env(db, clock, features=[Broken()], group_chat_id=GROUP)
    await env.ctx.topics.upsert(60, "work")
    work = _msg(1, "/quiet")
    work = work.model_copy(update={"message_thread_id": 60})
    await env.dp.feed_update(env.bot, Update(update_id=1, message=work))
    await env.dp.feed_update(env.bot, Update(update_id=2, message=_msg(2, "/привет", chat=GROUPMATES, user=501)))
    await env.dp.feed_update(env.bot, Update(update_id=3, message=_msg(3, "/spam1", chat=GROUPMATES, user=501)))
    await env.dp.feed_update(env.bot, Update(update_id=4, message=_msg(4, "/quiet")))
    rows = await env.ctx.db.fetchall("SELECT kind, key FROM usage_events WHERE kind = 'command'")
    assert [(r["kind"], r["key"]) for r in rows] == [("command", "quiet")]
    await env.bot.session.close()


async def _fails(handler, person, exc=None) -> bool:
    return await handler(ErrorEvent(update=Update(update_id=1), exception=exc or RuntimeError("his text")), ctx=person)


async def test_a_person_is_told_through_his_own_messenger_unless_he_was_removed(db, clock, tmp_path):
    from planner.bot.errors import GUEST_ERROR, build_error_handler
    from planner.tenants import Tenants
    from tests.fakes import FakeMessenger, make_env
    from tests.test_tenants import UID, tenant_of

    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.tenants = Tenants(e.ctx)
    t = await tenant_of(e.ctx, tmp_path, tg=FakeMessenger(chat_id=UID))
    handler = build_error_handler(e.ctx)
    try:
        # removed while his update ran (no longer in the registry): nothing to him, nothing to the owner
        assert await _fails(handler, t)
        assert t.tg.sent == [] and e.tg.sent == []
        # in the registry: one line to his chat from his own messenger, the owner's line from the owner's
        e.ctx.tenants.add(t)
        assert await _fails(handler, t)
        assert [(m.chat_id, m.text) for m in t.tg.sent] == [(UID, GUEST_ERROR)]
        assert [m.text for m in e.tg.sent] == [error_text("RuntimeError")]
        # the owner's failure is his own line only
        assert await _fails(handler, e.ctx, KeyError("x"))
        assert [m.text for m in e.tg.sent][1:] == [error_text("KeyError")] and len(t.tg.sent) == 1
    finally:
        await t.db.close()


async def test_a_person_who_cannot_be_written_to_does_not_break_the_report(db, clock, tmp_path):
    from planner.bot.errors import build_error_handler
    from planner.tenants import Tenants
    from tests.fakes import FakeMessenger, make_env
    from tests.test_tenants import UID, tenant_of

    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.tenants = Tenants(e.ctx)
    t = await tenant_of(e.ctx, tmp_path, tg=FakeMessenger(chat_id=UID))
    e.ctx.tenants.add(t)
    t.tg.fail_next("send", RuntimeError("Forbidden: bot was blocked by the user"))
    try:
        assert await _fails(build_error_handler(e.ctx), t)
        assert [m.text for m in e.tg.sent] == [error_text("RuntimeError")] and t.tg.sent == []
    finally:
        await t.db.close()


def test_the_error_key_has_the_kind_and_a_button_prefix_but_no_text():
    from planner.bot.errors import error_key

    def button(data):
        q = CallbackQuery(id="q", from_user=User(id=OWNER, is_bot=False, first_name="P"), chat_instance="c", data=data)
        return Update(update_id=1, callback_query=q)

    assert error_key("KeyError", button("cap:123:yes")) == "keyerror_cap"
    assert error_key("KeyError", Update(update_id=1, message=_msg(1, "/boom secret"))) == "keyerror_command"
    assert error_key("KeyError", Update(update_id=1, message=_msg(1, "secret"))) == "keyerror_message"
    assert error_key("KeyError", Update(update_id=1)) == "keyerror_update"
    key = error_key("AVeryLongExceptionNameThatGoesOnAndOnForever", button("acc:1"))
    assert len(key) <= 32 and key.endswith("_acc")


async def test_a_guest_failure_line_has_his_tag_and_no_text(db, clock, tmp_path, caplog):
    from planner import logtag
    from planner.bot.errors import build_error_handler
    from planner.storage import log_tag
    from planner.tenants import Tenants
    from tests.fakes import FakeMessenger, make_env
    from tests.test_tenants import UID, tenant_of

    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.tenants = Tenants(e.ctx)
    t = await tenant_of(e.ctx, tmp_path, tg=FakeMessenger(chat_id=UID))
    e.ctx.tenants.add(t)
    caplog.handler.addFilter(logtag.PersonFilter())
    try:
        with caplog.at_level(logging.ERROR, logger="planner.bot.errors"):
            await _fails(build_error_handler(e.ctx), t)
            await _fails(build_error_handler(e.ctx), e.ctx)
        guest, owner = [r for r in caplog.records if r.name == "planner.bot.errors"]
        assert guest.person == f" [{log_tag(t.owner.id)}]" and owner.person == ""
        assert "his text" not in guest.getMessage()  # the traceback is as before: the type and its own text
    finally:
        await t.db.close()
