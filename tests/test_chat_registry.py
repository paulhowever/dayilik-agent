"""A person's own group: the registry «chat → person» in data/common.db, the middleware
picking his context by a message from his group, and his context moved to another chat without a restart."""

import asyncio
from datetime import UTC, datetime

import pytest
from aiogram.types import Chat, Message, Update, User

from planner.context import build_tenant
from planner.db import Database
from planner.repo.users import ChatsRepo
from planner.tenants import Tenants
from tests.fakes import CHAT, OWNER, FakeMessenger, ScriptedLLM, make_env
from tests.test_tenants import UID, STRANGER, Probe, dm, live_pair

GROUP = -1005550001  # the guest's own forum group
OTHER = -1005550002  # someone else's group, never bound to him
GROUPMATES = -100777


async def common_db(tmp_path) -> ChatsRepo:
    db = Database(str(tmp_path / "common.db"), core=False)
    await db.connect()
    repo = ChatsRepo(db)
    await repo.setup()
    return repo


def in_group(user_id: int, text: str, *, chat_id: int = GROUP, msg_id: int = 1) -> Message:
    return Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC),
                   chat=Chat(id=chat_id, type="supergroup", is_forum=True, title="планер"),
                   from_user=User(id=user_id, is_bot=False, first_name="B"), text=text)


# --- the table ---

async def test_a_person_binds_one_group_and_a_group_has_one_person(tmp_path, clock):
    repo = await common_db(tmp_path)
    try:
        assert await repo.chat_of(UID) is None and await repo.all() == []
        await repo.bind(UID, GROUP, clock.now())
        assert await repo.chat_of(UID) == GROUP
        await repo.bind(UID, OTHER, clock.now())  # a new group replaces his old one
        assert [(c.chat_id, c.user_id) for c in await repo.all()] == [(OTHER, UID)]
        with pytest.raises(Exception):  # noqa: B017 - sqlite's IntegrityError: the group is his
            await repo.bind(STRANGER, OTHER, clock.now())
        assert await repo.chat_of(STRANGER) is None and await repo.chat_of(UID) == OTHER
        await repo.unbind(UID)
        assert await repo.chat_of(UID) is None and await repo.all() == []
    finally:
        await repo.db.close()


# --- the middleware ---

async def bound_pair(db, clock, tmp_path, features):
    """The owner and a guest whose context lives in his own group (the registry says so)."""
    return await live_pair(db, clock, tmp_path, owner_features=features, tenant_features=features, group=GROUP)


async def feed(e, message: Message) -> None:
    e.n += 1
    await e.dp.feed_update(e.bot, Update(update_id=e.n, message=message))


async def close(e) -> None:
    await e.t.db.close()
    await e.common.close()
    await e.bot.session.close()


async def test_a_guest_in_his_own_group_gets_his_context(db, clock, tmp_path):
    probe = Probe()
    e = await bound_pair(db, clock, tmp_path, [probe])
    try:
        assert e.t.owner.chat_id == GROUP and e.t.forum and e.t.owner.owns_chat(GROUP)
        await feed(e, in_group(UID, "/probe"))
        assert probe.seen == [UID]
        assert [getattr(m, "chat_id", None) for m in e.session.sends()] == [GROUP]
        await feed(e, dm(UID, "/probe", 2))  # his private chat stays his way in
        assert probe.seen == [UID, UID]
    finally:
        await close(e)


async def test_anyone_else_in_his_group_is_dropped_the_owner_too(db, clock, tmp_path):
    probe = Probe()
    e = await bound_pair(db, clock, tmp_path, [probe])
    try:
        await feed(e, in_group(STRANGER, "/probe"))
        await feed(e, in_group(OWNER, "/probe", msg_id=2))
        await feed(e, in_group(OWNER, "/whoami", msg_id=3))
        assert probe.seen == [] and e.session.sends() == []
    finally:
        await close(e)


async def test_an_unbound_group_is_dropped_and_the_owner_s_chats_work_as_before(db, clock, tmp_path):
    probe = Probe()
    e = await bound_pair(db, clock, tmp_path, [probe])
    try:
        await feed(e, in_group(UID, "/probe", chat_id=OTHER))
        assert probe.seen == [] and e.session.sends() == []
        await feed(e, in_group(OWNER, "/probe", chat_id=CHAT, msg_id=2))  # the owner's planner group
        assert probe.seen == [OWNER]
    finally:
        await close(e)


async def test_a_group_of_someone_no_longer_here_is_dropped(db, clock, tmp_path):
    """His row outlived him (/forget, the cleanup): his group is nobody's, nothing answers there."""
    probe = Probe()
    e = await bound_pair(db, clock, tmp_path, [probe])
    try:
        await e.ctx.tenants.remove(UID)
        await feed(e, in_group(UID, "/probe"))
        assert probe.seen == [] and e.session.sends() == []
    finally:
        await e.common.close()
        await e.bot.session.close()


# --- moving his context to another chat ---

async def moving_env(db, clock, tmp_path, *, features=None, fail=False):
    from planner.scheduler import CORE_JOBS, Scheduler

    e = await make_env(db, clock, data_dir=str(tmp_path), group_chat_id=GROUPMATES)
    tenants = Tenants(e.ctx)
    e.ctx.tenants = tenants
    e.ctx.scheduler = Scheduler(e.ctx)
    await e.ctx.scheduler.start(list(CORE_JOBS))
    repo = await common_db(tmp_path)
    await tenants.load_chats(repo)
    feats = features if features is not None else []
    built: list = []

    async def opener(user_id: int, db_: Database | None = None):
        if fail and built:
            raise RuntimeError("a feature's migration broke")
        if db_ is None:
            db_ = Database(str(tmp_path / f"{user_id}.db"))
            await db_.connect()
        chat = tenants.chat_of(user_id)
        ctx = await build_tenant(e.ctx, user_id, tg=FakeMessenger(chat_id=chat or user_id), db=db_,
                                 llm=ScriptedLLM(db_, clock), features=feats, chat_id=chat)
        built.append(ctx)
        return ctx

    tenants.opener = opener
    t = await opener(UID)
    tenants.add(t)
    await tenants.schedule(t, [j for f in feats for j in f.jobs()])
    e.t, e.repo = t, repo
    return e


async def end(e) -> None:
    e.ctx.scheduler.shutdown()
    await e.ctx.tenants.get(UID).db.close()
    await e.repo.db.close()


def his_jobs(e) -> set[str]:
    return {j.id for j in e.ctx.scheduler.sched.get_jobs() if j.id.startswith(f"{UID}:")}


async def test_moving_to_his_group_needs_no_restart_and_keeps_his_base_and_jobs(db, clock, tmp_path):
    probe = Probe()
    e = await moving_env(db, clock, tmp_path, features=[probe])
    try:
        old = e.t
        new = await e.ctx.tenants.move(UID, GROUP)
        assert e.ctx.tenants.get(UID) is new and new is not old
        assert new.owner.chat_id == GROUP and new.tg.chat_id == GROUP and new.db is old.db
        assert e.ctx.tenants.host(GROUP) == UID and await e.repo.chat_of(UID) == GROUP
        assert his_jobs(e) == {f"{UID}:probe.tick"}
        await e.ctx.scheduler.sched.get_job(f"{UID}:probe.tick").func()
        assert probe.ran == [UID]
        assert await new.db.fetchval("SELECT 1") == 1  # his base stayed open

        again = Tenants(e.ctx)  # the next start reads the registry
        await again.load_chats(e.repo)
        assert again.host(GROUP) == UID and again.chat_of(UID) == GROUP

        back = await e.ctx.tenants.move(UID, None)  # «верни в личку»
        assert back.owner.chat_id is None and back.tg.chat_id == UID
        assert e.ctx.tenants.host(GROUP) is None and await e.repo.chat_of(UID) is None
    finally:
        await end(e)


async def test_work_in_flight_finishes_on_the_old_context_while_new_updates_get_the_new(db, clock, tmp_path):
    e = await moving_env(db, clock, tmp_path)
    old = e.t
    gate = asyncio.Event()

    async def parsing() -> None:  # his message being parsed when the move comes
        await gate.wait()
        await old.kv.set("probe_mark", "дописал")
        await old.tg.send("ответ")

    busy = asyncio.create_task(old.inflight.run(parsing()))
    try:
        await asyncio.sleep(0)
        moving = asyncio.create_task(e.ctx.tenants.move(UID, GROUP))
        await asyncio.sleep(0.05)
        new = e.ctx.tenants.get(UID)
        assert new is not old and new.owner.chat_id == GROUP  # the next update is the new chat's at once
        assert not moving.done()  # the old features wait for his work before shutting down
        gate.set()
        await asyncio.gather(busy, moving)
        assert await new.kv.get("probe_mark") == "дописал"  # one base: nothing lost
        assert [s.chat_id for s in old.tg.sent] == [UID]  # the old work answered where it began
    finally:
        gate.set()
        await end(e)


async def test_a_move_from_his_own_handler_does_not_wait_for_itself(db, clock, tmp_path):
    """«Создать» runs in his context and moves it: the move must not wait for the handler calling it."""
    e = await moving_env(db, clock, tmp_path)
    try:
        new = await asyncio.wait_for(e.t.inflight.run(e.ctx.tenants.move(UID, GROUP)), timeout=5)
        assert new.owner.chat_id == GROUP
    finally:
        await end(e)


@pytest.mark.parametrize("chat", [CHAT, GROUPMATES, 12345, OTHER])
async def test_a_taken_or_wrong_chat_is_refused_and_nothing_changes(db, clock, tmp_path, chat):
    e = await moving_env(db, clock, tmp_path)
    try:
        if chat == OTHER:  # another person's group
            await e.repo.bind(STRANGER, OTHER, clock.now())
            await e.ctx.tenants.load_chats(e.repo)
        with pytest.raises(ValueError):
            await e.ctx.tenants.move(UID, chat)
        assert e.ctx.tenants.get(UID) is e.t and e.t.owner.chat_id is None
        assert await e.repo.chat_of(UID) is None and e.ctx.tenants.chat_of(UID) is None
    finally:
        await end(e)


async def test_a_failed_build_leaves_him_where_he_was(db, clock, tmp_path):
    probe = Probe()
    e = await moving_env(db, clock, tmp_path, features=[probe], fail=True)
    try:
        with pytest.raises(RuntimeError):
            await e.ctx.tenants.move(UID, GROUP)
        assert e.ctx.tenants.get(UID) is e.t and e.t.owner.chat_id is None
        assert await e.repo.chat_of(UID) is None and e.ctx.tenants.host(GROUP) is None
        assert his_jobs(e) == {f"{UID}:probe.tick"}  # his jobs never stopped
        assert await e.t.db.fetchval("SELECT 1") == 1
    finally:
        await end(e)


# --- the owner of an instance: his chat over .env ---

async def test_the_owner_s_registry_chat_overrides_env_and_no_row_changes_nothing(tmp_path, clock):
    from planner.app import owner_chat
    from planner.config import Settings

    settings = Settings(_env_file=None, owner_id=OWNER, planner_chat_id=CHAT, data_dir=str(tmp_path))  # type: ignore[call-arg]
    assert await owner_chat(settings) == CHAT  # no common.db yet: .env as it is
    repo = await common_db(tmp_path)
    try:
        await repo.bind(UID, GROUP, clock.now())
        assert await owner_chat(settings) == CHAT  # someone else's row is not his
        await repo.bind(OWNER, OTHER, clock.now())
        assert await owner_chat(settings) == OTHER
    finally:
        await repo.db.close()


async def test_the_owner_s_row_is_not_a_guest_route(tmp_path, clock, db):
    """His group goes through settings (PLANNER_CHAT_ID), never through a person's branch."""
    e = await make_env(db, clock, data_dir=str(tmp_path))
    repo = await common_db(tmp_path)
    try:
        await repo.bind(OWNER, OTHER, clock.now())
        tenants = Tenants(e.ctx)
        await tenants.load_chats(repo)
        assert tenants.host(OTHER) is None
    finally:
        await repo.db.close()


async def test_while_his_new_context_builds_his_group_is_not_routed_to_the_old_one(db, clock, tmp_path):
    """The map flips with the context: a message from the new group never reaches the private-chat context."""
    e = await moving_env(db, clock, tmp_path)
    gate = asyncio.Event()
    build = e.ctx.tenants.opener

    async def slow(user_id, db_=None):
        await gate.wait()
        return await build(user_id, db_)

    e.ctx.tenants.opener = slow
    try:
        moving = asyncio.create_task(e.ctx.tenants.move(UID, GROUP))
        await asyncio.sleep(0.01)
        assert e.ctx.tenants.host(GROUP) is None and e.ctx.tenants.get(UID) is e.t
        assert e.ctx.tenants.chat_of(UID) == GROUP  # what his new context is built on
        gate.set()
        new = await moving
        assert e.ctx.tenants.host(GROUP) == UID and e.ctx.tenants.get(UID) is new
    finally:
        gate.set()
        await end(e)
