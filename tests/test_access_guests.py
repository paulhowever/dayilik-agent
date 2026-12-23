"""Access and guests: removing a person mid-answer, old buttons of an earlier life, a failed
load, a long /users, a double /forget, the old guests once, a revoked person's own exit, guests' /help and /memory,
a failed wipe on /forget, the heartbeat on getUpdates only."""

import asyncio
import shutil
from datetime import UTC, datetime, timedelta

import pytest
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from planner import tenants as tenants_mod
from planner.bot.handlers_core import GUEST_HELP, MAIN_ONLY
from planner.features.base import Feature
from planner.services import access as acc
from planner.services.access import Access
from planner.storage import user_dir
from tests.fakes import OWNER, live_env, telegram_error, test_bot
from tests.test_access import (
    UID,
    UID2,
    MARK,
    Welcome,
    buttons,
    full_help,
    let_in,
    make_access,
    press,
    said,
    say,
    started,
    stopped,
    texts,
    to,
)


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path)))
    e.welcome = Welcome()
    await make_access(e, tmp_path, features=[e.welcome])
    e.tmp = tmp_path
    yield e
    await stopped(e)


async def press_at(e, uid, data, when, *, text="квитанция"):
    """A button under a message of uid's private chat sent at `when`."""
    e.n += 1
    shown = Message(message_id=e.n, date=when, chat=Chat(id=uid, type="private"),
                    from_user=User(id=1, is_bot=True, first_name="bot"), text=text)
    query = CallbackQuery(id=str(e.n), from_user=User(id=uid, is_bot=False, first_name="X"), chat_instance="c",
                          message=shown, data=data)
    await e.dp.feed_update(e.bot, Update(update_id=e.n, callback_query=query))


def owner_warnings(e):
    return [getattr(m, "text", "") or "" for m in e.session.sends() if "⚠️" in (getattr(m, "text", "") or "")]


# --- removing a person waits for his handler (the model takes up to 90 s), then cancels; no ⚠️ ---

async def test_revoke_during_a_slow_model_call_waits_for_the_answer(env, monkeypatch):
    t = await let_in(env)
    llm = t.llm
    called, answer = asyncio.Event(), asyncio.Event()

    async def slow(task, schema, data_class, *, system, content, **kw):
        called.set()
        await answer.wait()  # the model is still thinking while the owner revokes
        await llm.usage.add_tokens(env.ctx.clock.today(), "m", 10, 10, task=task)
        return {"text": "вот ответ модели", "refs": [], "action": "", "action_arg": ""}

    removing, remove = asyncio.Event(), env.ctx.tenants.remove

    async def remove_seen(uid, **kw):
        removing.set()
        await remove(uid, **kw)  # takes him off the registry at once, then waits for his handler

    monkeypatch.setattr(llm, "complete", slow)
    monkeypatch.setattr(env.ctx.tenants, "remove", remove_seen)
    asked = asyncio.create_task(say(env, UID, "как дела?"))
    await called.wait()
    revoking = asyncio.create_task(press(env, OWNER, f"acc:rv:{UID}", text="Свободных мест"))
    await asyncio.wait_for(removing.wait(), 5)  # after the revoke's own base writes
    await asyncio.sleep(0.05)  # time enough to finish, were it not waiting for his handler
    assert env.ctx.tenants.get(UID) is None and not revoking.done() and not asked.done()
    answer.set()
    await asyncio.gather(asked, revoking)
    assert any("вот ответ модели" in m for m in texts(env, UID))
    assert owner_warnings(env) == []


async def test_a_handler_past_the_removal_grace_is_cancelled_before_the_base_closes(env, monkeypatch):
    monkeypatch.setattr(tenants_mod, "REMOVE_GRACE", 0.2)
    t = await let_in(env)
    reached = []

    async def stuck() -> None:
        await asyncio.sleep(30)
        reached.append(await t.kv.get("x"))

    task = asyncio.create_task(t.inflight.run(stuck()))
    await asyncio.sleep(0.01)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await env.ctx.tenants.remove(UID)
    assert loop.time() - t0 < 5 and task.cancelled() and reached == []


async def test_a_failure_of_a_removed_persons_handler_is_not_reported_to_the_owner(env):
    t = await let_in(env)
    from planner.bot.errors import build_error_handler

    on_error = build_error_handler(env.ctx)
    await env.ctx.tenants.remove(UID)

    class Event:
        exception = RuntimeError("Database is not connected")
        update = Update(update_id=1)

    assert await on_error(Event(), ctx=t) is True  # type: ignore[arg-type]
    assert owner_warnings(env) == []


# --- a button from his previous life (before this consent) is dropped ---

async def test_a_button_older_than_his_consent_is_dropped(env):
    await let_in(env)
    old = datetime(2026, 10, 10, 9, 0, tzinfo=UTC)  # a week before this consent: his first life
    answered = len(env.session.named("AnswerCallbackQuery"))
    await press_at(env, UID, "acc:fg", old)
    assert env.ctx.tenants.get(UID) is not None  # «Да, удалить всё» of the old life did nothing
    assert acc.FORGOTTEN not in texts(env, UID)
    assert len(env.session.named("AnswerCallbackQuery")) == answered + 1  # but the spinner stops


async def test_a_button_sent_in_the_second_of_the_consent_still_works(env, clock):
    clock.set(clock.now().replace(microsecond=700_000))
    await let_in(env)
    same_second = clock.now().astimezone(UTC).replace(microsecond=0)  # Telegram's dates have no fractions
    await press_at(env, UID, "acc:fg", same_second)
    assert acc.FORGOTTEN in texts(env, UID)


# --- a failed load closes the door instead of opening it ---

async def _failed_access(env, monkeypatch):
    fresh = Access(env.ctx, env.access.repo.db, open_tenant=env.access.open_tenant)

    async def broken():
        raise RuntimeError("database is locked")

    monkeypatch.setattr(fresh.repo, "all", broken)
    try:  # what app.start_access does
        await fresh.load()
    except RuntimeError:
        pass
    env.ctx.access = fresh
    return fresh


async def test_a_failed_load_keeps_a_banned_person_out(env, monkeypatch):
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ban:{UID}")
    fresh = await _failed_access(env, monkeypatch)
    assert not fresh.loaded
    fresh.monotonic = lambda: 10**9  # past the throttle
    await say(env, UID, "/start")
    assert (await fresh.repo.get(UID)).status == "blocked"
    assert texts(env, UID)[-1] == acc.CLOSED
    await say(env, UID2, "/start")
    assert await fresh.repo.get(UID2) is None  # nothing is written either


async def test_a_failed_load_refuses_the_owners_decisions(env, monkeypatch):
    await say(env, UID, "/start")
    fresh = await _failed_access(env, monkeypatch)
    fresh.users[UID] = env.access.users[UID]  # even with a row in memory
    _, answer = await fresh.decide(UID, "ok")
    assert answer == acc.NOT_LOADED and (await fresh.repo.get(UID)).status == "pending"
    assert await fresh.unblock(UID) == acc.NOT_LOADED


# --- /users stays one message ---

async def test_users_stays_within_telegram_limits(env, clock):
    now = clock.now()
    for i in range(80):  # rejected long ago: their 30 days ran out
        uid = 7000000 + i
        await env.access.repo.request(uid, f"Спамер номер {i}", f"spam{i}", now)
        env.access.users[uid] = await env.access.repo.decide(uid, "blocked", OWNER, now,
                                                             until=now + timedelta(days=acc.REJECT_DAYS))
    for i in range(60):  # banned for good
        uid = 8000000 + i
        await env.access.repo.request(uid, f"Бан номер {i}", f"ban{i}", now)
        env.access.users[uid] = await env.access.repo.decide(uid, "blocked", OWNER, now)
    clock.set(now + timedelta(days=60))
    await env.access.daily()
    assert await env.access.repo.get(7000000) is None and 7000000 not in env.access.users
    assert await env.access.repo.get(8000000) is not None
    text, markup = await env.access.users_view()
    assert len(text) <= 4096 and sum(len(r) for r in markup.inline_keyboard) <= 100
    assert "60" in text and "Бан номер 5" not in text
    page, more = await env.access.blocked_view(0)
    assert len(page) <= 4096 and sum(len(r) for r in more.inline_keyboard) <= 100
    assert f"acc:ub:{8000000}" in [b.callback_data for row in more.inline_keyboard for b in row]


async def test_the_blocked_list_opens_from_users(env):
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ban:{UID}")
    text, markup = await env.access.users_view()
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "acc:bl:0" in data and f"acc:ub:{UID}" not in data
    await press(env, OWNER, "acc:bl:0", text=text)
    (edit,) = env.session.named("EditMessageText")[-1:]
    assert "Гость" in edit.text and f"acc:ub:{UID}" in buttons(edit)


# --- a double «Да, удалить всё» ---

async def test_a_double_tap_on_forget_is_one_forget_at_once(env):
    await let_in(env)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    await asyncio.gather(press(env, UID, "acc:fg"), press(env, UID, "acc:fg"))
    assert loop.time() - t0 < 2
    assert texts(env, UID).count(acc.FORGOTTEN) == 1
    assert acc.FORGETTING in [a.text for a in env.session.named("AnswerCallbackQuery")]


# --- ALLOWED_USERS becomes requests once ---

async def test_old_guests_become_requests_only_once(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path), allowed_users=f"{UID2}"))
    await make_access(e, tmp_path)
    try:
        assert e.access.users[UID2].status == "pending"
        await e.access.repo.delete(UID2)  # e.g. he /forget-ed or the owner unblocked him
        e.access.users.pop(UID2)
        await e.access.load()  # the next restart
        assert UID2 not in e.access.users and await e.access.repo.get(UID2) is None
        assert len(to(e, OWNER)) == 1
    finally:
        await stopped(e)


# --- a revoked person may still /export and /forget ---

async def test_a_revoked_person_can_export_and_forget(env):
    await let_in(env)
    await press(env, OWNER, f"acc:rv:{UID}", text="Свободных мест")
    folder = user_dir(env.tmp, UID)
    assert folder.exists()
    docs = len(env.session.named("SendDocument"))
    await say(env, UID, "/export")
    assert len(env.session.named("SendDocument")) == docs + 1
    env.access.monotonic = lambda: 10**9  # past the throttle
    await say(env, UID, "/forget")
    ask = to(env, UID)[-1]
    assert ask.text == acc.FORGET_ASK and buttons(ask) == ["acc:fg", "acc:fgno"]
    await press(env, UID, "acc:fg")
    assert not folder.exists() and acc.FORGOTTEN_REVOKED in texts(env, UID)
    row = env.access.users[UID]
    assert row.status == "blocked" and row.revoked_at is None and row.consent_at is None  # the ban stays
    await say(env, UID, "привет")
    assert texts(env, UID)[-1] == acc.FORGOTTEN_REVOKED  # silence again


async def broken_export(uid):
    raise OSError("no space left on device")


async def test_a_failed_export_tells_him(env):
    await let_in(env)
    env.access.export = broken_export
    before = len(to(env, UID))
    await say(env, UID, "/export")
    assert env.session.named("SendDocument") == [] and len(to(env, UID)) == before + 1


async def test_a_failed_export_of_a_revoked_person_tells_him(env):
    await let_in(env)
    await press(env, OWNER, f"acc:rv:{UID}", text="Свободных мест")  # the archive goes with the revoke
    env.access.export = broken_export
    before = len(to(env, UID))
    await say(env, UID, "/export")
    assert len(to(env, UID)) == before + 1 and texts(env, UID)[-1] == acc.EXPORT_FAILED


async def test_an_archive_that_fails_with_the_revoke_tells_him(env):
    await let_in(env)
    env.access.export = broken_export
    await press(env, OWNER, f"acc:rv:{UID}", text="Свободных мест")
    assert texts(env, UID)[-2:] == [said(acc.REVOKED), acc.EXPORT_FAILED]  # «архив — ниже» is not his last word
    assert env.session.named("SendDocument") == [] and env.access.users[UID].revoked_at is not None


async def test_an_archive_telegram_refuses_tells_him(env):
    await let_in(env)
    await press(env, OWNER, f"acc:rv:{UID}", text="Свободных мест")
    docs = len(env.session.named("SendDocument"))
    env.session.fail_next("SendDocument", telegram_error("bad_request", "Bad Request: file is too big"))
    await say(env, UID, "/export")
    assert len(env.session.named("SendDocument")) == docs and texts(env, UID)[-1] == acc.EXPORT_FAILED


async def test_a_person_who_blocked_the_bot_does_not_break_the_revoke(env):
    await let_in(env)
    before = len(to(env, UID))
    for method in ("SendMessage", "SendDocument", "SendMessage"):  # REVOKED, the archive, the line about it
        env.session.fail_next(method, telegram_error("forbidden"))
    await press(env, OWNER, f"acc:rv:{UID}", text="Свободных мест")
    assert len(to(env, UID)) == before and owner_warnings(env) == []
    assert env.access.users[UID].revoked_at is not None


# --- a guest's /help and /memory ---

class Owny(Feature):
    name = "owny"

    def help(self) -> list[str]:
        return ["/settings mine — владельца", "/routines — владельца", "", "/okay — всех"]


async def test_a_guests_help_lists_no_owner_command(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path)))
    await make_access(e, tmp_path, features=[Owny()])
    try:
        await let_in(e)
        lines = (await full_help(e, UID)).replace("• ", "").splitlines()
        assert "/okay — всех" in lines
        assert "/settings mine — владельца" not in lines  # his own /settings is GUEST_HELP's line, not a feature's
        assert not [ln for ln in lines if ln.startswith("/") and ln.split()[0].lstrip("/") in MAIN_ONLY
                    and ln not in GUEST_HELP]
        assert any(ln.startswith("/memory") for ln in lines)
    finally:
        await stopped(e)


async def test_a_guests_help_is_a_map_of_five_sections_with_his_own_times(db, clock, tmp_path):
    """«Что я делаю сам» first, his morning time and quiet hours in it, no word about the broker's
    token, the feature lines by their prefix; the owner's /help is CORE_HELP as before."""
    class Lines(Feature):
        name = "lines"

        def help(self) -> list[str]:
            return []

        async def guest_help(self, ctx):
            return ["включи: /markets — курсы и крипта (сначала включи в daylik)", "/ping — что-то своё",
                    "/dd — дубль строки, что уже есть в карте"]

    e = await started(await live_env(db, clock, data_dir=str(tmp_path)))
    await make_access(e, tmp_path, features=[Lines()])
    try:
        guest = await let_in(e)
        await guest.kv.set("morning_time", "09:15")
        await guest.kv.set("quiet_hours", "22:00-07:00")
        text = await full_help(e, UID)
        assert text.startswith("Что я делаю сам")
        heads = [ln for ln in text.splitlines() if ln and not ln.startswith(("•", "/"))]
        assert heads == ["Что я делаю сам", "Что мне кидать", "Что спросить", "Включить", "Твоё"]
        assert "утро в 09:15" in text and "22:00–07:00" in text
        assert "Т-Инвестиц" not in text and "токен" not in text
        include = text.split("Включить")[1].split("Твоё")[0]
        assert "/markets — курсы и крипта" in include and "включи:" not in text
        assert "/ping — что-то своё" in text.split("Твоё")[1]  # a command, no prefix: «Твоё»
        assert "/dd — дубль строки" in text.split("Что спросить")[1].split("Включить")[0]  # by its command
        assert "daylik" in include
        assert "/users" not in text and "/status" not in text
    finally:
        await stopped(e)


async def test_a_guest_sees_and_forgets_only_his_own_memory(env):
    await env.ctx.kv.set("memory_facts", [{"text": f"факт {MARK}", "at": "16.10"}])
    t = await let_in(env)
    await t.kv.set("memory_facts", [{"text": "зал по вторникам", "at": "16.10"}])
    await say(env, UID, "/memory")
    shown = texts(env, UID)[-1]
    assert "зал по вторникам" in shown and MARK not in shown
    await say(env, UID, "/memory -1")
    assert await t.kv.get("memory_facts") == [] and len(await env.ctx.kv.get("memory_facts")) == 1


# --- /forget with a failed wipe ---

async def test_forget_with_a_failed_wipe_is_retried_by_the_daily_job(env, clock, monkeypatch):
    await let_in(env)
    folder = user_dir(env.tmp, UID)
    real = shutil.rmtree

    def broken(path, *a, **kw):
        raise OSError("busy")

    monkeypatch.setattr(acc.shutil, "rmtree", broken)
    await press(env, UID, "acc:fg")
    assert folder.exists() and said(acc.NOT_WIPED) in texts(env, UID)
    row = env.access.users[UID]
    assert row.status == "blocked" and row.revoked_at is not None
    monkeypatch.setattr(acc.shutil, "rmtree", real)
    clock.set(clock.now() + timedelta(days=1))
    await env.access.daily()
    assert not folder.exists()
    # his own exit, not a ban: the row goes, «Захочешь вернуться — /start» holds
    assert UID not in env.access.users and await env.access.repo.get(UID) is None


# --- the heartbeat follows getUpdates only ---

async def test_only_get_updates_refreshes_the_heartbeat(tmp_path):
    from aiogram.methods import GetUpdates, SendMessage

    from planner.liveness import TelegramLiveness

    async def ok(bot, method):
        return []

    mw = TelegramLiveness(tmp_path)
    bot = test_bot()
    await mw(ok, bot, SendMessage(chat_id=1, text="x"))
    assert mw.last_ok is None
    await mw(ok, bot, GetUpdates())
    assert mw.fresh()


# --- one line of the guest's own usage under his name in /users ---

async def test_users_shows_a_guest_s_usage_for_14_days(env, clock):
    t = await let_in(env)
    await t.db.execute("DELETE FROM usage_events")  # the consent itself noted buttons: start from a clean slate
    now = clock.now()

    async def at(days_ago, kind, key):
        when = (now - timedelta(days=days_ago)).isoformat()
        await t.db.execute("INSERT INTO usage_events (at, kind, key) VALUES (?, ?, ?)", (when, kind, key))

    for d in (0, 1, 1, 3):
        await at(d, "capture", "recorded")
    await at(3, "capture", "wrong")
    await at(5, "command", "undo")
    await at(5, "assistant", "question")
    await at(2, "brief", "morning")  # the job, not the person: no day of action
    await at(20, "capture", "recorded")  # outside the window
    text, _ = await env.access.users_view()
    assert ("за 14 дн.: дней с делом 4, записей 4, со сроком 0, «Не то»/undo 2, вопросов 1, утр 1, "
            "приложение: 0 дн.") in text
    assert len(text) <= 4096


async def test_users_shows_no_usage_line_for_a_silent_guest(env):
    t = await let_in(env)
    await t.db.execute("DELETE FROM usage_events")
    text, _ = await env.access.users_view()
    assert "дней с делом" not in text
