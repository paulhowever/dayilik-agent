"""`is_main` split into two meanings on the context.

`runs_instance` — the process's host (the owner): the jobs of the process, the groupmates' chat, the access service,
parse_misses, the line about a failed start. `forum` — this person has a planner group with topics: the plan roles,
the parser's roles. A guest has neither; the solo owner (an empty PLANNER_CHAT_ID) runs the instance without a forum
and gets the roles of a private chat.
"""

from __future__ import annotations

from types import SimpleNamespace

from planner.bot.middleware import is_allowed
from planner.config import Settings
from planner.context import build_context, build_tenant
from planner.db import Database
from planner.features.proactive import ProactiveFeature
from planner.packs import guest_jobs
from planner.tenants import Tenants
from planner.topics import PLAN_ROLES
from tests.fakes import CHAT, OWNER, FakeMessenger, ScriptedLLM, installed, make_env, prod_guest_features

UID = 5550011
GROUP = -100777

# A guest's jobs as they were before the split: his core three and proactive's two (packs.guest_jobs).
GUEST_JOBS = {"core.housekeeping", "core.outbox", "core.reminders", "proactive.deadlines", "proactive.morning",
              "markets.alert",  # his own alert over the process's one poll
              "core.looks",  # deploy/peek.sh's looks told to him, hourly
              "mycal.sync", "board.daily",  # his own calendar by its link, every 30 minutes
              "proactive.monthly", "sport.sync"}  # his month on the 1st; his football, once he turns it on


async def tenant_of(main, tmp_path, *, features=None):
    db = Database(str(tmp_path / f"{UID}.db"))
    await db.connect()
    return await build_tenant(main, UID, tg=FakeMessenger(chat_id=UID), db=db, llm=ScriptedLLM(db, main.clock),
                              features=features or [])


async def solo_ctx(db, clock, tmp_path, group_chat_id: int | None = None):
    settings = Settings(_env_file=None, owner_id=OWNER, bot_token="x",  # pyright: ignore[reportCallIssue]
                        data_dir=str(tmp_path), group_chat_id=group_chat_id)
    return await build_context(settings, tg=FakeMessenger(chat_id=OWNER), llm=ScriptedLLM(db, clock),
                               calendar_port=None, clock=clock, features=[], db=db)


async def test_the_two_meanings_on_the_owner_a_guest_and_the_solo_owner(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        assert e.ctx.runs_instance and e.ctx.forum
        assert not t.runs_instance and not t.forum
    finally:
        await t.db.close()
    solo = await solo_ctx(db, clock, tmp_path / "solo")
    assert solo.runs_instance and not solo.forum


async def test_jobs_by_context_before_and_after(db, clock, tmp_path):
    """The lists did not move: the guest's are his five; the owner's are OWNER_JOBS (test_owner_snapshot). The
    process's own work inside a shared job (the access cleanup) stays the owner's."""
    here = {j for j in GUEST_JOBS if j.startswith("core.") or installed(j.split(".")[0])}
    assert {j.id for j in guest_jobs(prod_guest_features())} == here

    from planner.scheduler import _access_job

    e = await make_env(db, clock, data_dir=str(tmp_path), features=[ProactiveFeature()])
    t = await tenant_of(e.ctx, tmp_path, features=[ProactiveFeature()])
    try:
        ran: list[int | None] = []

        def daily_of(ctx):
            async def daily() -> None:
                ran.append(ctx.owner.id)
            return daily

        for ctx in (e.ctx, t):
            ctx.access = SimpleNamespace(daily=daily_of(ctx))  # type: ignore[assignment]
            await _access_job(ctx)
        assert ran == [OWNER]  # the process's cleanup: once, the owner's
    finally:
        await t.db.close()


async def test_the_groupmates_chat_is_only_the_process_hosts(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path), group_chat_id=GROUP)
    t = await tenant_of(e.ctx, tmp_path)
    try:
        assert e.ctx.group_chat == GROUP and t.group_chat is None
    finally:
        await t.db.close()
    solo = await solo_ctx(db, clock, tmp_path / "solo", group_chat_id=GROUP)
    assert solo.group_chat == GROUP  # the solo owner still hosts the process


async def test_the_solo_owner_gets_the_roles_of_a_private_chat_not_the_forums(db, clock, tmp_path):
    solo = await solo_ctx(db, clock, tmp_path)
    assert await solo.plan_roles() == ("summary",)
    assert solo.parser.roles is not None and await solo.parser.roles() == ("summary",)
    e = await make_env(db, clock, data_dir=str(tmp_path / "forum"))
    assert await e.ctx.plan_roles() == PLAN_ROLES and e.ctx.parser.roles is None  # the forum: as it was


async def test_a_guest_being_forgotten_is_not_let_in_by_is_allowed(db, clock, tmp_path):
    """is_allowed asks the registry who this id is, like the middleware's _person, not settings.owner."""
    e = await make_env(db, clock, data_dir=str(tmp_path))
    tenants = Tenants(e.ctx)
    t = await tenant_of(e.ctx, tmp_path)
    tenants.add(t)
    settings = e.ctx.settings
    try:
        assert is_allowed(settings, tenants=tenants, user_id=OWNER, chat_id=OWNER, chat_type="private", text="лаба")
        assert is_allowed(settings, tenants=tenants, user_id=OWNER, chat_id=CHAT, chat_type="supergroup", text="лаба")
        assert not is_allowed(settings, tenants=tenants, user_id=UID, chat_id=UID, chat_type="private", text="лаба")
        tenants._people.pop(UID)  # what remove() does first: during /forget he is out of the registry
        assert tenants.person(UID) is None
        assert not is_allowed(settings, tenants=tenants, user_id=UID, chat_id=UID, chat_type="private", text="лаба")
    finally:
        await t.db.close()
