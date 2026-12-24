"""Several people in one process: a context per person, chosen per update; his jobs, his chat.

The invariant: nothing of the owner's (plan, notes, profile, memory) reaches
another person's context, in what the model is told or in what is sent, and everything sent for him goes to his
chat only.
"""

from datetime import UTC, datetime, timedelta

import pytest
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Chat, Message, Update, User

from planner.context import build_tenant
from planner.db import Database
from planner.features.base import Feature, JobSpec
from planner.models import Item, ItemStatus, ItemType
from planner.storage import log_tag
from planner.tenants import Tenants
from tests.fakes import CHAT, OWNER, FakeMessenger, ScriptedLLM, live_env, make_env, prod_guest_features

UID = 5550001
STRANGER = 5550002
MARK = "СЕКРЕТ-ВЛАДЕЛЬЦА-42"


def dm(user_id: int, text: str, msg_id: int = 1) -> Message:
    return Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC),
                   chat=Chat(id=user_id, type="private"), from_user=User(id=user_id, is_bot=False, first_name="B"),
                   text=text)


async def tenant_of(owner_ctx, tmp_path, *, tg=None, features=None, user_id=UID, chat_id=None):
    db = Database(str(tmp_path / f"{user_id}.db"))
    await db.connect()
    return await build_tenant(owner_ctx, user_id, tg=tg or FakeMessenger(chat_id=chat_id or user_id), db=db,
                              llm=ScriptedLLM(db, owner_ctx.clock), features=features or [], chat_id=chat_id)


async def test_a_tenant_context_is_his_own(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path), group_chat_id=-100777)
    t = await tenant_of(e.ctx, tmp_path)
    try:
        assert t.owner.id == UID and t.owner.dm_chat == UID and t.owner.chat_id is None
        assert not t.owner.in_planner(CHAT) and not t.owner.owns_chat(OWNER)
        assert t.group_chat is None and e.ctx.group_chat == -100777  # the groupmates' chat is the owner's layer
        assert t.path("about.md") == tmp_path / "users" / str(UID) / "about.md"
        assert t.vault.root == tmp_path / "users" / str(UID) / "vault"
        assert t.layout.vault_out == tmp_path / "users" / str(UID) / "vault_out"
        assert t.calendar_port is None and not t.calendar.enabled
        assert t.inflight is not e.ctx.inflight and t.clock is e.ctx.clock
        assert t.tenants is None and e.ctx.tenants is None  # only the owner's context gets the registry (app.py)
        await e.ctx.items.insert(Item(type=ItemType.TASK, title=MARK, topic="summary", status=ItemStatus.ACTIVE))
        assert MARK not in [i.title for i in await t.items.open_items()]
    finally:
        await t.db.close()


async def test_the_registry_finds_a_person_and_forgets_him(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    tenants = Tenants(e.ctx)
    t = await tenant_of(e.ctx, tmp_path)
    tenants.add(t)
    assert tenants.get(UID) is t and tenants.get(OWNER) is None and tenants.get(STRANGER) is None
    assert tenants.contexts() == [e.ctx, t]
    await tenants.remove(UID)
    assert tenants.get(UID) is None and tenants.contexts() == [e.ctx]


async def test_person_by_id_is_the_owner_main_an_approved_one_his_own_nobody_else_none(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    tenants = Tenants(e.ctx)
    t = await tenant_of(e.ctx, tmp_path)
    tenants.add(t)
    assert tenants.person(OWNER) is e.ctx
    assert tenants.person(UID) is t
    assert tenants.person(STRANGER) is None and tenants.person(None) is None
    assert tenants.get(OWNER) is None  # get() stays the approved people only
    await tenants.remove(UID)
    assert tenants.person(UID) is None


async def test_person_is_none_for_him_while_he_is_being_removed(db, clock, tmp_path):
    """A /forget or a revoke in progress: his next message must not get his context (his base is closing)."""
    import asyncio

    e = await make_env(db, clock, data_dir=str(tmp_path))
    tenants = Tenants(e.ctx)
    t = await tenant_of(e.ctx, tmp_path)
    tenants.add(t)
    gate = asyncio.Event()
    busy = asyncio.create_task(t.inflight.run(gate.wait()))  # his handler holds the removal open
    await asyncio.sleep(0)
    removing = asyncio.create_task(tenants.remove(UID))
    await asyncio.sleep(0.01)
    assert not removing.done() and tenants.person(UID) is None
    gate.set()
    await asyncio.gather(busy, removing)
    assert tenants.person(UID) is None


class Probe(Feature):
    """A feature with a command and a job, to see which context runs them."""

    name = "probe"

    def __init__(self) -> None:
        self.seen: list[int | None] = []
        self.ran: list[int | None] = []

    def router(self) -> Router:
        router = Router(name="probe")

        @router.message(Command("probe"))
        async def probe(message: Message, ctx) -> None:
            self.seen.append(ctx.owner.id)
            await ctx.tg.send("probe ok", chat_id=message.chat.id)

        return router

    def jobs(self) -> list[JobSpec]:
        async def tick(ctx) -> None:
            self.ran.append(ctx.owner.id)

        return [JobSpec("probe.tick", tick, interval_seconds=60)]


async def live_pair(db, clock, tmp_path, *, owner_features, tenant_features, group=None):
    """The owner and UID through the real dispatcher; `group`: UID's context lives in his own group (the registry
    in common.db says so, e.common), else in his private chat."""
    from planner.bot.dispatcher import build_dispatcher
    from planner.tg import BotMessenger

    e = await live_env(db, clock, features=owner_features, data_dir=str(tmp_path))
    tenants = Tenants(e.ctx)
    e.ctx.tenants = tenants
    e.common = None
    if group is not None:
        from planner.repo.users import ChatsRepo

        e.common = Database(str(tmp_path / "common.db"), core=False)
        await e.common.connect()
        repo = ChatsRepo(e.common)
        await repo.setup()
        await repo.bind(UID, group, clock.now())
        await tenants.load_chats(repo)
    t = await tenant_of(e.ctx, tmp_path, tg=BotMessenger(e.bot, group or UID), features=tenant_features,
                        chat_id=tenants.chat_of(UID) if group is not None else None)
    tenants.add(t)
    e.dp = build_dispatcher(e.ctx, tenants)
    e.t, e.n = t, 0
    return e


async def feed(e, message: Message) -> None:
    e.n += 1
    await e.dp.feed_update(e.bot, Update(update_id=e.n, message=message))


async def test_an_update_from_an_approved_person_runs_in_his_context(db, clock, tmp_path):
    probe = Probe()
    e = await live_pair(db, clock, tmp_path, owner_features=[probe], tenant_features=[probe])
    try:
        await feed(e, dm(UID, "/probe"))
        await feed(e, dm(OWNER, "/probe", 2))
        assert probe.seen == [UID, OWNER]
        assert [getattr(m, "chat_id", None) for m in e.session.sends()] == [UID, OWNER]
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_a_feature_off_for_him_never_answers_him(db, clock, tmp_path):
    probe = Probe()
    e = await live_pair(db, clock, tmp_path, owner_features=[probe], tenant_features=[])
    try:
        await feed(e, dm(UID, "/probe"))
        assert probe.seen == []
        assert all("probe ok" not in (getattr(m, "text", "") or "") for m in e.session.sends())
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_a_person_outside_his_private_chat_gets_nothing(db, clock, tmp_path):
    """In the owner's planner group an approved person is a stranger like any other: dropped."""
    probe = Probe()
    e = await live_pair(db, clock, tmp_path, owner_features=[probe], tenant_features=[probe])
    try:
        forum = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")
        msg = Message(message_id=5, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=forum,
                      from_user=User(id=UID, is_bot=False, first_name="B"), text="/probe")
        await feed(e, msg)
        assert probe.seen == [] and e.session.sends() == []
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_the_owner_goes_through_the_owner_branch_and_a_stranger_is_dropped(db, clock, tmp_path):
    """The one fork in the middleware is Tenants.person: the owner is `main` (his own handlers, no person branch)."""
    probe = Probe()
    e = await live_pair(db, clock, tmp_path, owner_features=[probe], tenant_features=[probe])
    try:
        await feed(e, dm(OWNER, "/probe"))
        await feed(e, dm(STRANGER, "/probe", 2))
        assert probe.seen == [OWNER]
        assert [getattr(m, "chat_id", None) for m in e.session.sends()] == [OWNER]
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_a_person_being_removed_is_answered_by_nobody(db, clock, tmp_path):
    import asyncio

    probe = Probe()
    e = await live_pair(db, clock, tmp_path, owner_features=[probe], tenant_features=[probe])
    gate = asyncio.Event()
    busy = asyncio.create_task(e.t.inflight.run(gate.wait()))
    await asyncio.sleep(0)
    removing = asyncio.create_task(e.ctx.tenants.remove(UID))
    try:
        await asyncio.sleep(0.01)
        await feed(e, dm(UID, "/probe"))
        assert probe.seen == []  # not his context, not the owner's
    finally:
        gate.set()
        await asyncio.gather(busy, removing)
        await e.bot.session.close()


async def test_his_jobs_run_on_his_context_and_stop_when_he_is_removed(db, clock, tmp_path):
    from planner.scheduler import CORE_JOBS, Scheduler, tenant_core_jobs

    probe = Probe()
    e = await make_env(db, clock, data_dir=str(tmp_path), features=[probe])
    t = await tenant_of(e.ctx, tmp_path, features=[probe])
    tenants = Tenants(e.ctx)
    owner_s = Scheduler(e.ctx)
    e.ctx.scheduler = owner_s
    await owner_s.start(list(CORE_JOBS) + probe.jobs())
    try:
        tenants.add(t)
        await tenants.schedule(t, tenant_core_jobs() + probe.jobs())
        ids = {j.id for j in owner_s.sched.get_jobs()}
        assert f"{UID}:probe.tick" in ids and "probe.tick" in ids and f"{UID}:core.reminders" in ids
        # process jobs and the owner's integrations are not his
        assert not {f"{UID}:core.heartbeat", f"{UID}:core.vault", f"{UID}:core.pinned"} & ids
        await owner_s.sched.get_job(f"{UID}:probe.tick").func()
        assert probe.ran == [UID]
        await tenants.remove(UID)
        assert not [i for i in (j.id for j in owner_s.sched.get_jobs()) if i.startswith(f"{UID}:")]
    finally:
        owner_s.shutdown()


async def test_his_reminders_outbox_and_cleanup_run_on_his_base_with_his_quiet_hours(db, clock, tmp_path):
    """His three core jobs on the process's scheduler, each run on his context: his reminder to his chat, his
    deferred message held by his quiet hours (not the owner's) and sent after them, his old rows pruned; the
    owner's base and chat untouched by any of them."""
    from planner.scheduler import CORE_JOBS, Scheduler, tenant_core_jobs
    from planner.services import reminders

    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    tenants = Tenants(e.ctx)
    owner_s = Scheduler(e.ctx)
    e.ctx.scheduler = owner_s
    await owner_s.start(list(CORE_JOBS))
    try:
        tenants.add(t)
        await tenants.schedule(t, tenant_core_jobs())

        async def his(job: str) -> None:
            await owner_s.sched.get_job(f"{UID}:core.{job}").func()

        now = clock.now()  # Friday 12:00
        await reminders.add(t, "позвонить маме", now - timedelta(minutes=1), chat_id=UID, thread_id=None)
        await reminders.add(e.ctx, "владельца", now - timedelta(minutes=1), chat_id=CHAT, thread_id=None)
        await his("reminders")
        assert [(s.chat_id, s.text) for s in t.tg.sent] == [(UID, "⏰ позвонить маме")]
        assert e.tg.sent == [] and await reminders.upcoming(e.ctx) != []  # the owner's is his own job's

        await t.kv.set("quiet_hours", "11:00-13:00")  # his night is now; the owner's (23:30-08:00) is not
        assert await t.notifier.send("test", "его сводка") is None
        await his("outbox")
        assert [s.text for s in t.tg.sent] == ["⏰ позвонить маме"]  # still his quiet hours: held
        clock.set(now + timedelta(hours=1, minutes=5))
        await his("outbox")
        assert [(s.chat_id, s.text) for s in t.tg.sent][-1] == (UID, "его сводка") and e.tg.sent == []
        assert await e.ctx.db.fetchval("SELECT COUNT(*) FROM outbox") == 0

        old = (now - timedelta(days=40)).isoformat()
        for ctx in (t, e.ctx):
            await ctx.db.execute("INSERT INTO reminders (chat_id, thread_id, text, due_at, created_at, sent) "
                                 "VALUES (?, NULL, 'давнее', ?, ?, 1)", (UID, old, old))
        await his("housekeeping")
        assert await t.db.fetchval("SELECT COUNT(*) FROM reminders WHERE text = 'давнее'") == 0
        assert await e.ctx.db.fetchval("SELECT COUNT(*) FROM reminders WHERE text = 'давнее'") == 1
    finally:
        owner_s.shutdown()
        await t.db.close()


# --- a guest's profile --------------------------------------------------------------

class Recorder:
    """A paid provider that records the requests and reports token usage."""

    paid = True

    def __init__(self, tokens=1000):
        self.requests = []
        self.tokens = tokens

    async def complete(self, req):
        self.requests.append((req.model, req.session))
        req.usage = {"model": req.model, "prompt": self.tokens, "completion": 0}
        return {"text": "ок"}


async def test_his_model_is_max_never_ultra_and_his_cache_session_is_his(db, clock, tmp_path):
    from planner.tenants import TENANT_MODEL, tenant_llm

    e = await make_env(db, clock, data_dir=str(tmp_path))
    rec = Recorder()
    e.ctx.llm.providers = {"gigachat": rec}
    t = await tenant_of(e.ctx, tmp_path)
    try:
        llm = tenant_llm(e.ctx, t.usage, UID)
        await llm.complete("assistant", {}, "text", system="s", content="c", session="dayilik-assistant-2026-10-16")
        await llm.complete("weekly_review", {}, "text", system="s", content="c", model="GigaChat-3-Ultra")
        assert TENANT_MODEL == "GigaChat-2-Max"
        assert [m for m, _ in rec.requests] == [TENANT_MODEL, TENANT_MODEL]
        assert all(log_tag(UID) in s and str(UID) not in s for _, s in rec.requests)
        assert rec.requests[0][1] != "dayilik-assistant-2026-10-16"  # never the owner's cached prefix
        assert llm.providers["gigachat"] is rec  # one provider: one GigaChat stream and token for the process
    finally:
        await t.db.close()


async def test_a_dry_max_pool_falls_to_pro_not_ultra():
    from planner.llm.base import LLMRequest
    from planner.llm.gigachat_provider import GigaChatProvider

    p = GigaChatProvider("k", model="GigaChat-3-Ultra", fallback_models=("GigaChat-2-Max", "GigaChat-2-Pro"))
    p.exhausted.add("GigaChat-2-Max")
    req = LLMRequest("assistant", "s", "c", {}, 100, "low", "GigaChat-2-Max")
    assert p._models(req) == ["GigaChat-2-Pro"]
    p.exhausted.add("GigaChat-2-Pro")
    assert p._models(req) == ["GigaChat-2-Max"]  # all dry: his own model is asked (and says so), never Ultra


async def test_his_daily_tokens_are_capped(db, clock, tmp_path):
    from planner.llm.base import BudgetExceeded
    from planner.tenants import DAILY_TOKENS, tenant_llm

    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.llm.providers = {"gigachat": Recorder(tokens=DAILY_TOKENS)}
    t = await tenant_of(e.ctx, tmp_path)
    try:
        llm = tenant_llm(e.ctx, t.usage, UID)
        await llm.complete("assistant", {}, "text", system="s", content="c")
        with pytest.raises(BudgetExceeded, match=rf"^{DAILY_TOKENS} tokens used today$"):  # his, not the group's
            await llm.complete("assistant", {}, "text", system="s", content="c")
        assert len(e.ctx.llm.providers["gigachat"].requests) == 1
        assert await e.ctx.usage.tokens_between(clock.today(), clock.today()) == {}  # counted on his base only
    finally:
        await t.db.close()


async def test_his_monthly_tokens_are_capped_and_last_month_does_not_count(db, clock, tmp_path):
    from planner.llm.base import BudgetExceeded
    from planner.tenants import MONTHLY_TOKENS, tenant_llm

    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.llm.providers = {"gigachat": Recorder(tokens=10)}
    t = await tenant_of(e.ctx, tmp_path)
    try:
        llm = tenant_llm(e.ctx, t.usage, UID)
        first = clock.today().replace(day=1)
        await t.usage.add_tokens(first - timedelta(days=1), "m", MONTHLY_TOKENS, 0)  # 30.09: another month
        await llm.complete("assistant", {}, "text", system="s", content="c")  # a call goes through
        await t.usage.add_tokens(first, "m", MONTHLY_TOKENS - 10 - 1, 0)  # earlier this month, not today
        await llm.complete("assistant", {}, "text", system="s", content="c")  # one token below the ceiling
        with pytest.raises(BudgetExceeded, match="this month"):
            await llm.complete("assistant", {}, "text", system="s", content="c")
        assert len(e.ctx.llm.providers["gigachat"].requests) == 2
    finally:
        await t.db.close()


async def test_his_monthly_ceiling_is_the_owners_setting_live_and_one_million_by_default(db, clock, tmp_path):
    from planner.llm.base import BudgetExceeded
    from planner.tenants import MONTHLY_TOKENS, guest_monthly_tokens, tenant_llm

    e = await make_env(db, clock, data_dir=str(tmp_path))
    assert await guest_monthly_tokens(e.ctx) == MONTHLY_TOKENS == 1_000_000  # nothing set: behaviour unchanged
    e.ctx.llm.providers = {"gigachat": Recorder(tokens=10)}
    t = await tenant_of(e.ctx, tmp_path)
    try:
        llm = tenant_llm(e.ctx, t.usage, UID)
        await t.usage.add_tokens(clock.today().replace(day=1), "m", 20_000, 0)
        await llm.complete("assistant", {}, "text", system="s", content="c")  # 20 000 of a million: passes
        await e.ctx.kv.set("guest_monthly_tokens", "20000")  # the owner lowers it: the very next call is stopped
        with pytest.raises(BudgetExceeded, match="this month"):
            await llm.complete("assistant", {}, "text", system="s", content="c")
        await e.ctx.kv.set("guest_monthly_tokens", "30000000")  # and raises it: live again
        await llm.complete("assistant", {}, "text", system="s", content="c")
    finally:
        await t.db.close()


async def test_all_tenants_together_stop_at_the_group_cap(db, clock, tmp_path):
    from planner.llm.base import BudgetExceeded
    from planner.tenants import tenant_llm

    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.llm.providers = {"gigachat": Recorder()}
    t = await tenant_of(e.ctx, tmp_path)
    try:
        async def spent() -> int:
            return 40_000 * 5  # daily × the default places

        llm = tenant_llm(e.ctx, t.usage, UID, group_today=spent)
        try:
            await llm.complete("assistant", {}, "text", system="s", content="c")
        except BudgetExceeded:
            pass
        else:
            raise AssertionError("the group cap let a call through")
    finally:
        await t.db.close()


async def test_his_assistant_has_no_owner_profile_history_or_vault(db, clock, tmp_path):
    from planner.services import assistant

    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        t.path("about.md").parent.mkdir(parents=True, exist_ok=True)
        system = await assistant.system_prompt(t, capture_on=True)
        assert "Вопросы по истории" not in system and "О владельце" not in system
        assert "топике «бот»" not in system and "личном чате с ботом" in system
        assert "Запись в план" in system  # capture is his core loop
        owner = await assistant.system_prompt(e.ctx, capture_on=True)
        assert "Вопросы по истории" in owner
    finally:
        await t.db.close()


async def test_the_owner_s_commands_are_not_his(db, clock, tmp_path):
    e = await live_pair(db, clock, tmp_path, owner_features=[], tenant_features=prod_guest_features())
    try:
        # /memory is his own (tests/test_access_guests.py): it reads his base; /day, /week and a few /settings are
        # his (tests/test_guest_days.py)
        for n, cmd in enumerate(("/status", "/q лаба", "/topics", "/mute me", "/review"), start=10):  # /month is his
            await feed(e, dm(UID, cmd, n))
        texts = [getattr(m, "text", "") or "" for m in e.session.sends()]
        assert texts and all("только у владельца бота" in t for t in texts), texts
        assert all(getattr(m, "chat_id", None) == UID for m in e.session.sends())
        from tests.test_access import full_help

        help_text = await full_help(e, UID)
        assert "/status" not in help_text and "/undo" in help_text
    finally:
        await e.t.db.close()
        await e.bot.session.close()


def test_a_person_in_the_logs_is_a_hash():
    from planner.storage import log_tag

    assert log_tag(UID) != log_tag(STRANGER) and str(UID) not in log_tag(UID) and len(log_tag(UID)) == 9


async def test_the_owner_s_routine_defaults_are_not_his(db, clock, tmp_path):
    from planner.services import assistant

    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        assert await t.kv.get("classes") == [] and await t.kv.get("lab_day") is None
        facts = await assistant.facts(t)
        assert "английский" not in facts and "тренировки" not in facts
    finally:
        await t.db.close()


async def test_a_feature_that_fails_for_him_is_told_to_the_owner(db, clock, tmp_path):
    class Broken(Feature):
        name = "broken"

        async def on_startup(self, ctx) -> None:
            raise RuntimeError("boom")

    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path, features=[Broken()])
    try:
        assert t.failed_features == ["broken"]
        assert any("не запустилось: broken" in s.text for s in e.tg.sent)
        assert all("broken" not in s.text for s in t.tg.sent)
    finally:
        await t.db.close()


async def test_the_group_count_survives_a_person_joining_mid_count(db, clock, tmp_path):
    import asyncio
    from types import SimpleNamespace

    e = await make_env(db, clock, data_dir=str(tmp_path))
    tenants = Tenants(e.ctx)

    def person(uid, on_count=None):
        async def tokens_between(_start, _end):
            await asyncio.sleep(0)
            if on_count is not None:
                on_count()
            return {"m": (1, 1)}

        return SimpleNamespace(owner=SimpleNamespace(id=uid), runs_instance=False,
                               usage=SimpleNamespace(tokens_between=tokens_between))

    tenants.add(person(UID, on_count=lambda: tenants.add(person(STRANGER))))
    assert await tenants.tokens_today() == 2  # the one who joined during the count is counted next time


async def test_a_failed_build_closes_the_base_it_opened(db, clock, tmp_path, monkeypatch):
    """build_context failing after db.connect() must not leave the connection open, one more per retry."""
    import planner.context as context

    e = await make_env(db, clock, data_dir=str(tmp_path))
    opened: list[Database] = []

    class Spy(Database):
        async def connect(self) -> None:
            await super().connect()
            opened.append(self)

    async def boom(*args, **kwargs):
        raise RuntimeError("build failed")

    monkeypatch.setattr(context, "Database", Spy)
    monkeypatch.setattr(context, "build_context", boom)
    with pytest.raises(RuntimeError):
        await build_tenant(e.ctx, UID, tg=FakeMessenger(chat_id=UID), features=[])
    (base,) = opened
    assert base._conn is None


async def test_a_second_remove_waits_for_the_first(db, clock, tmp_path):
    """A revoke and /forget at once: the second must not go on while his base is still open."""
    import asyncio

    e = await make_env(db, clock, data_dir=str(tmp_path))
    tenants = Tenants(e.ctx)
    t = await tenant_of(e.ctx, tmp_path)
    tenants.add(t)
    gate = asyncio.Event()
    busy = asyncio.create_task(t.inflight.run(gate.wait()))  # his handler, still parsing
    await asyncio.sleep(0)
    first = asyncio.create_task(tenants.remove(UID))
    await asyncio.sleep(0)
    second = asyncio.create_task(tenants.remove(UID))
    await asyncio.sleep(0.01)
    assert not second.done()
    gate.set()
    await asyncio.gather(busy, first, second)
    assert second.done()


async def test_his_provider_order_is_the_owner_s_llm_order(db, clock, tmp_path):
    """A guest's chain follows LLM_ORDER like the owner's, not the providers as built."""
    from planner.tenants import tenant_llm

    e = await make_env(db, clock, data_dir=str(tmp_path))
    claude, giga = Recorder(), Recorder()
    e.ctx.llm.providers = {"gigachat": giga, "anthropic": claude}
    e.ctx.llm.paid_order = ["anthropic"]
    t = await tenant_of(e.ctx, tmp_path)
    try:
        await tenant_llm(e.ctx, t.usage, UID).complete("assistant", {}, "text", system="s", content="c")
        assert len(claude.requests) == 1 and giga.requests == []
    finally:
        await t.db.close()


async def test_his_cache_session_is_not_his_telegram_id(db, clock):
    """The X-Session-ID GigaChat sees carries the log tag, not the raw id."""
    from planner.repo.small import UsageRepo
    from planner.storage import log_tag
    from planner.tenants import tenant_llm

    e = await make_env(db, clock)
    llm = tenant_llm(e.ctx, UsageRepo(db), UID)
    assert llm.session_tag == log_tag(UID) and str(UID) not in (llm.session_tag or "")


async def test_usage_a_guest_s_events_go_to_his_base_and_his_status_shows_only_his(db, clock, tmp_path):
    from planner.bot.handlers_core import status_answer

    probe = Probe()
    e = await live_pair(db, clock, tmp_path, owner_features=[probe], tenant_features=[probe])
    try:
        await feed(e, dm(UID, "/probe"))
        await feed(e, dm(UID, "/probe", 2))
        await feed(e, dm(OWNER, "/probe", 3))

        async def kinds(ctx):
            return [(r["kind"], r["key"]) for r in await ctx.db.fetchall("SELECT kind, key FROM usage_events")]

        assert await kinds(e.t) == [("command", "probe")] * 2
        assert await kinds(e.ctx) == [("command", "probe")]
        assert "command:probe 2" in await status_answer(e.t)
        assert "command:probe 1" in await status_answer(e.ctx)
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_deadline_buttons_guest(db, clock, tmp_path):
    """A guest has no planner group: his deadline message is kept under his private chat, so a press
    refreshes it and a second tap does not advance the stage again."""
    from datetime import timedelta

    from aiogram.types import CallbackQuery

    from planner.features.proactive import ProactiveFeature, store
    from planner.features.proactive.deadlines import run_deadlines

    proactive = ProactiveFeature()  # the routers are the owner's; the guest answers where he has the same feature
    e = await live_pair(db, clock, tmp_path, owner_features=[proactive], tenant_features=[proactive])

    async def press_his(data: str, under: int) -> None:
        e.n += 1
        shown = Message(message_id=under, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC),
                        chat=Chat(id=UID, type="private"), from_user=User(id=1, is_bot=True, first_name="planner"),
                        text="⏰")
        query = CallbackQuery(id=str(e.n), from_user=User(id=UID, is_bot=False, first_name="B"), chat_instance="c",
                              message=shown, data=data)
        await e.dp.feed_update(e.bot, Update(update_id=e.n, callback_query=query))

    try:
        today = e.t.clock.now().replace(hour=0, minute=0, second=0, microsecond=0)
        lab = await e.t.items.insert(Item(type=ItemType.DEADLINE, title="отчёт", topic="summary", stage="do",
                                          status=ItemStatus.ACTIVE, start_at=today + timedelta(days=1), all_day=True))
        msg_id = await run_deadlines(e.t)
        assert msg_id is not None
        (sent,) = e.session.sends()
        assert sent.chat_id == UID
        assert await store.load_prompt(e.t.db, UID, msg_id) is not None  # kept under his chat, not under 0
        assert await store.load_prompt(e.t.db, 0, msg_id) is None

        edits = len(e.session.named("EditMessageText"))
        await press_his(f"p:done:{lab.id}", msg_id)
        refreshed = e.session.named("EditMessageText")[edits:]
        assert [(m.chat_id, m.message_id) for m in refreshed] == [(UID, msg_id)]
        assert "дальше: задефать" in refreshed[0].text
        assert (await e.t.items.get(lab.id)).stage == "defend"

        await press_his(f"p:done:{lab.id}", msg_id)  # the second tap changes nothing
        assert [m.text for m in e.session.named("AnswerCallbackQuery")] == ["Стадия: задефать", "Уже отмечено"]
        assert (await e.t.items.get(lab.id)).stage == "defend"
        assert len(e.session.named("EditMessageText")) == edits + 1
        assert await store.load_prompt(e.ctx.db, 0, msg_id) is None  # nothing of his reached the owner's base
    finally:
        await e.t.db.close()
        await e.bot.session.close()


# --- a budget per person, the group ceiling is daily × max_users ------------------------------------------------
async def _two_guests(e, tmp_path):
    a = await tenant_of(e.ctx, tmp_path, user_id=UID)
    b = await tenant_of(e.ctx, tmp_path, user_id=STRANGER)
    e.ctx.tenants = tenants = Tenants(e.ctx)
    tenants.add(a)
    tenants.add(b)
    return tenants, a, b


async def test_his_daily_ceiling_is_the_owners_setting(db, clock, tmp_path):
    from planner.llm.base import BudgetExceeded
    from planner.tenants import tenant_llm

    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.llm.providers = {"gigachat": Recorder(tokens=1000)}
    await e.ctx.kv.set("guest_daily_tokens", "1000")
    t = await tenant_of(e.ctx, tmp_path)
    try:
        llm = tenant_llm(e.ctx, t.usage, UID)
        await llm.complete("assistant", {}, "text", system="s", content="c")
        with pytest.raises(BudgetExceeded, match=r"^1000 tokens used today$"):
            await llm.complete("assistant", {}, "text", system="s", content="c")
    finally:
        await t.db.close()


@pytest.mark.parametrize(("places", "spent", "passes"), [(3, 119_999, True), (3, 120_000, False), (5, 120_000, True)])
async def test_the_group_ceiling_is_the_daily_tokens_times_the_places(db, clock, tmp_path, places, spent, passes):
    """40 000 × max_users, not a constant: at three places 120 000 is the ceiling, at five it is 200 000."""
    from planner.llm.base import BudgetExceeded
    from planner.tenants import tenant_llm

    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.llm.providers = {"gigachat": Recorder()}
    await e.ctx.kv.set("max_users", str(places))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        async def group_today() -> int:
            return spent

        llm = tenant_llm(e.ctx, t.usage, UID, group_today=group_today)
        if passes:
            await llm.complete("assistant", {}, "text", system="s", content="c")
        else:
            with pytest.raises(BudgetExceeded, match="by everyone but the owner"):
                await llm.complete("assistant", {}, "text", system="s", content="c")
    finally:
        await t.db.close()


async def test_a_guest_who_spent_his_day_leaves_the_others_their_answers(db, clock, tmp_path):
    from planner.llm.base import BudgetExceeded
    from planner.tenants import DAILY_TOKENS, tenant_llm

    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.llm.providers = {"gigachat": Recorder(tokens=DAILY_TOKENS)}
    tenants, a, b = await _two_guests(e, tmp_path)
    try:
        la = tenant_llm(e.ctx, a.usage, UID, group_today=tenants.tokens_today, on_tokens=tenants.note_tokens)
        lb = tenant_llm(e.ctx, b.usage, STRANGER, group_today=tenants.tokens_today, on_tokens=tenants.note_tokens)
        await la.complete("assistant", {}, "text", system="s", content="c")  # his whole day in one call
        with pytest.raises(BudgetExceeded, match=rf"^{DAILY_TOKENS} tokens used today$"):
            await la.complete("assistant", {}, "text", system="s", content="c")
        await lb.complete("assistant", {}, "text", system="s", content="c")  # the other still gets his
        assert len(e.ctx.llm.providers["gigachat"].requests) == 2
        assert await tenants.tokens_today() == 2 * DAILY_TOKENS
    finally:
        await a.db.close()
        await b.db.close()


async def test_the_other_guests_bases_are_not_queried_on_every_call(db, clock, tmp_path):
    """The group count is seeded once and then kept by the calls' own tokens, not summed over all the bases."""
    from planner.tenants import tenant_llm

    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.llm.providers = {"gigachat": Recorder(tokens=10)}
    tenants, a, b = await _two_guests(e, tmp_path)
    try:
        asked = []
        real = b.usage.tokens_between

        async def counting(start, end):
            asked.append(start)
            return await real(start, end)

        b.usage.tokens_between = counting
        la = tenant_llm(e.ctx, a.usage, UID, group_today=tenants.tokens_today, on_tokens=tenants.note_tokens)
        for _ in range(5):
            await la.complete("assistant", {}, "text", system="s", content="c")
        assert len(asked) <= 1, f"his base was queried {len(asked)} times for 5 calls of another guest"
        assert await tenants.tokens_today() == 50  # still right: the five calls are counted
    finally:
        await a.db.close()
        await b.db.close()


# --- his own group: the guest set there, the same invariant ---

HIS_GROUP = -1005550009
HIS_BOT_TOPIC = 7


def in_his_group(user_id: int, text: str, msg_id: int = 1) -> Message:
    return Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC),
                   chat=Chat(id=HIS_GROUP, type="supergroup", is_forum=True, title="планер"),
                   from_user=User(id=user_id, is_bot=False, first_name="B"), text=text,
                   message_thread_id=HIS_BOT_TOPIC, is_topic_message=True)


async def test_the_guest_set_works_in_his_own_group_and_sends_only_there(db, clock, tmp_path):
    """The guest's features start on a context with a group; his talk, his news and his morning run there, every
    send goes to his group, nothing of the owner's reaches him, and someone else in his group is not read."""
    from planner.features.proactive.morning import run_morning
    from tests.test_capture import news, says

    e = await live_pair(db, clock, tmp_path, owner_features=[], tenant_features=prod_guest_features(),
                        group=HIS_GROUP)
    try:
        t = e.t
        assert t.failed_features == [] and t.forum and t.owner.chat_id == HIS_GROUP
        await t.topics.upsert(HIS_BOT_TOPIC, "бот", role="bot")
        await e.ctx.items.insert(Item(type=ItemType.TASK, title=MARK, topic="summary", status=ItemStatus.ACTIVE))
        t.llm.responses["assistant"] = says("сегодня пусто")
        await feed(e, in_his_group(UID, "что у меня сегодня?"))
        t.llm.responses["assistant"] = news(lines="лаба по стате до 17.10")
        await feed(e, in_his_group(UID, "лаба по стате до 17.10", 2))
        await run_morning(t)
        asked = len(t.llm.requests)
        sent = e.session.sends()
        await feed(e, in_his_group(STRANGER, "лаба по матану до 18.10", 3))
        assert len(t.llm.requests) == asked and len(e.session.sends()) == len(sent)  # not read, not answered
        assert "матан" not in " ".join(i.title for i in await t.items.open_items())
        texts = " ".join(getattr(m, "text", "") or "" for m in sent)
        assert "сегодня пусто" in texts and "лаба по стате" in texts, texts
        assert all(getattr(m, "chat_id", None) == HIS_GROUP for m in sent)
        assert MARK not in texts and all(MARK not in f"{r.system}{r.content}" for r in t.llm.requests)
        assert e.llm.requests == []
    finally:
        await e.t.db.close()
        await e.common.close()
        await e.bot.session.close()
