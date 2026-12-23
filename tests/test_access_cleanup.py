"""The way in leaves one live message per step. «Заявка ушла» is deleted
once the owner decides, the welcome with «Настроить утро» once «Готово» brings the one with the summary, a
repeated /start keeps one copy; the consent and the summary are never deleted, nor anything he wrote. A delete is a
try: refused — silence, no line to him or the owner, no retry. The ids live in the base, so a restart between the
send and the delete still deletes."""

from aiogram.types import Message

from planner.services import access as acc
from planner.services.access import setup
from tests.fakes import OWNER, live_env, telegram_error
from tests.test_access import (  # noqa: F401 - env: a fixture
    UID, UID2, Welcome, env, let_in, make_access, press, said, say, started, stopped, texts, to)


def record_ids(e) -> dict[int, int]:
    """id(method) -> the message_id Telegram gave it, for every message the bot posts from now on."""
    found: dict[int, int] = {}
    real = e.session.make_request

    async def record(bot, method, timeout=None):  # noqa: ASYNC109 - aiogram's API
        result = await real(bot, method, timeout)
        if isinstance(result, Message):
            found[id(method)] = result.message_id
        return result

    e.session.make_request = record
    return found


def deleted(e, uid=UID) -> list[int]:
    return [m.message_id for m in e.session.named("DeleteMessage") if m.chat_id == uid]


def sent_id(e, ids, text, uid=UID) -> int:
    (m,) = [m for m in to(e, uid) if (getattr(m, "text", None) or getattr(m, "caption", None)) == text]
    return ids[id(m)]


async def through(e, uid=UID) -> bool:
    """«Готово» on «Твоё утро»: the setup is over."""
    return await setup.finish(e.ctx.tenants.get(uid), {"time": "10:00", "name": "", "markets": None})


async def restarted(e, uid=UID):
    """His context closed and opened again, as a deploy does: the resume steps run."""
    await e.ctx.tenants.remove(uid)
    ctx = await e.access._start_or_report(uid)
    await e.access._resume(ctx)
    return ctx


async def test_the_request_line_goes_at_the_decision_the_welcome_at_done(env):  # noqa: F811
    ids = record_ids(env)
    await let_in(env, app=True)
    request = sent_id(env, ids, said(acc.REQUEST_SENT))
    consent = sent_id(env, ids, said(acc.LET_IN_NO_APP))
    welcome = ids[id(to(env, UID)[-1])]
    assert deleted(env) == [request]  # the owner let him in: the request line has done its work
    await say(env, UID, "/undo")  # an /undo before «Готово» cleans nothing
    assert deleted(env) == [request]
    assert await through(env)
    assert deleted(env) == [request, welcome]
    assert ids[id(to(env, UID)[-1])] not in deleted(env) and consent not in deleted(env)  # the summary stays


async def test_a_rejection_deletes_the_request_line(env):  # noqa: F811
    ids = record_ids(env)
    await say(env, UID, "/start")
    request = sent_id(env, ids, said(acc.REQUEST_SENT))
    await press(env, OWNER, f"acc:no:{UID}")
    assert deleted(env) == [request] and said(acc.REJECTED) in texts(env, UID)


async def test_a_refused_delete_says_nothing_to_anyone_and_the_summary_stands(env):  # noqa: F811
    await let_in(env, app=True)
    env.session.fail_next("DeleteMessage", telegram_error("forbidden", "Forbidden: bot was blocked by the user"))
    n, m = len(to(env, UID)), len(to(env, OWNER))
    assert await through(env)
    assert texts(env, UID)[-1].startswith("Готово, это твой планер.\nНастроил: утро в 10:00.")
    assert len(to(env, UID)) == n + 1 and len(to(env, OWNER)) == m  # the summary only: no line to him or the owner
    tries = len(env.session.named("DeleteMessage"))
    assert not await through(env)  # a repeat tap: no retry of the refused one
    await restarted(env)
    assert len(env.session.named("DeleteMessage")) == tries


async def test_a_restart_before_done_still_deletes_the_welcome(env):  # noqa: F811
    ids = record_ids(env)
    await let_in(env, app=True)
    welcome = ids[id(to(env, UID)[-1])]
    await restarted(env)
    assert await through(env)
    assert welcome in deleted(env)


async def test_a_repeated_start_keeps_one_copy(env):  # noqa: F811
    ids = record_ids(env)
    await let_in(env, app=True)
    await through(env)
    before = set(deleted(env))
    for _ in range(3):
        await say(env, UID, "/start")
    starts = [ids[id(m)] for m in to(env, UID) if getattr(m, "text", None) == acc.START]
    assert len(starts) == 3 and set(deleted(env)) - before == set(starts[:2])


async def test_never_his_own_messages_nor_anything_in_the_owners_chat(env):  # noqa: F811
    await let_in(env, app=True)
    await say(env, UID, "/start")
    await through(env)
    for command in ("/start", "/help"):
        await say(env, OWNER, command)
    his = set(range(1, env.n + 1))  # his updates carry message ids 1..n (tests.test_access.say)
    assert not set(deleted(env)) & his
    assert {m.chat_id for m in env.session.named("DeleteMessage")} == {UID}


async def test_two_guests_clean_their_own_chats_only(env):  # noqa: F811
    await let_in(env, UID, app=True)
    await let_in(env, UID2, app=True)
    await through(env, UID)
    assert len(deleted(env, UID)) == 2 and len(deleted(env, UID2)) == 1  # his request line: his setup is open


async def test_consent_in_the_chat_deletes_only_the_request_line(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path)))
    try:
        await make_access(e, tmp_path, features=[Welcome()])
        ids = record_ids(e)
        await let_in(e)
        request = sent_id(e, ids, said(acc.REQUEST_SENT), UID)
        assert texts(e, UID)[-1].startswith("Готово, это твой планер.\n") and deleted(e) == [request]
    finally:
        await stopped(e)
