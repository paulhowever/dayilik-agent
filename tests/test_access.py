"""Access for anyone but the owner: a request, the owner's buttons, consent, exit.

Through the production dispatcher and a recording Bot: what a stranger gets is exactly what would reach Telegram.
An unapproved person gets nothing but the request receipt (no model call, nothing of the owner's); only the
owner's id decides; revoking closes his context at once and his folder 30 days later.
"""

import asyncio
import io
import re
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from planner.bot.dispatcher import build_dispatcher
from planner.config import Settings
from planner.context import build_tenant
from planner.db import Database
from planner.features.base import Feature, JobSpec
from planner.llm import build_llm
from planner.models import Item, ItemStatus, ItemType
from planner.repo.small import UsageRepo
from planner.repo.users import UsersRepo
from planner.scheduler import Scheduler
from planner.services import access as acc
from planner.services import ceilings
from planner.services.access import Access, model_terms
from planner.services.access.decisions import WELCOME
from planner.settings import default_of
from planner.storage import DB_NAME, person_layout, user_dir
from planner.tenants import Tenants
from planner.tg import BotMessenger
from tests.fakes import CHAT, OWNER, ScriptedLLM, installed, live_env, prod_guest_features

UID = 5550001
UID2 = 5550002
MARK = "СЕКРЕТ-ВЛАДЕЛЬЦА-42"


class Welcome(Feature):
    """Stands in for study and proactive: an onboarding step and a «proactive.morning» job."""

    name = "welcome"

    def __init__(self) -> None:
        self.steps: list[int | None] = []
        self.mornings: list[int | None] = []

    def jobs(self) -> list[JobSpec]:
        async def morning(ctx) -> None:
            self.mornings.append(ctx.owner.id)

        return [JobSpec("proactive.morning", morning, schedule="08:30")]

    async def on_startup(self, ctx) -> None:
        async def step(c) -> None:
            self.steps.append(c.owner.id)

        if not ctx.runs_instance:
            ctx.onboarding.append(step)


async def make_access(e, tmp_path, *, features=None):
    common = Database(str(tmp_path / acc.COMMON_DB), core=False)
    await common.connect()
    e.tenant_llms = []

    async def open_tenant(uid):
        db = Database(person_layout(e.ctx.settings, uid).db)
        await db.connect()
        llm = ScriptedLLM(db, e.ctx.clock)
        e.tenant_llms.append(llm)
        return await build_tenant(e.ctx, uid, tg=BotMessenger(e.bot, uid), db=db, llm=llm,
                                  features=prod_guest_features() if features is None else list(features))

    async def in_group(uid):
        return uid == UID

    e.access = Access(e.ctx, common, open_tenant=open_tenant, member=in_group)
    e.ctx.access = e.access
    await e.access.load()
    return e.access


NAME = "Аня"  # the owner_name the tests run with


def said(text: str) -> str:
    """The text as the bot sends it with the default settings: the owner's name, the guest's ceilings."""
    for what, key in ceilings.SETTING.items():
        text = text.replace(f"{{{what}}}", str(default_of(key)))
    return acc.named(model_terms.fill(text, ["gigachat"]), NAME)  # the scripted model of the tests stands under it


async def started(e):
    await e.ctx.kv.set("owner_name", NAME)
    e.session.responses["EditMessageText"] = True  # aiogram returns Message | bool: the recorder needs a value
    e.ctx.tenants = Tenants(e.ctx)
    e.dp = build_dispatcher(e.ctx, e.ctx.tenants)
    e.sched = Scheduler(e.ctx)
    e.ctx.scheduler = e.sched
    await e.sched.start([])
    e.n = 0
    return e


async def stopped(e):
    e.sched.shutdown()
    await e.ctx.tenants.close()
    await e.access.repo.db.close()


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path)))
    e.welcome = Welcome()
    await make_access(e, tmp_path, features=[e.welcome])
    e.tmp = tmp_path
    yield e
    await stopped(e)


def dm(uid, text, msg_id=1, *, name="Гость", username="mate"):
    return Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC),
                   chat=Chat(id=uid, type="private"),
                   from_user=User(id=uid, is_bot=False, first_name=name, username=username), text=text)


async def say(e, uid, text, **kw):
    e.n += 1
    await e.dp.feed_update(e.bot, Update(update_id=e.n, message=dm(uid, text, e.n, **kw)))


async def press(e, uid, data, *, text="карточка"):
    """A button under a message in uid's private chat, pressed by uid."""
    e.n += 1
    shown = Message(message_id=e.n, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC),
                    chat=Chat(id=uid, type="private"), from_user=User(id=1, is_bot=True, first_name="bot"), text=text)
    query = CallbackQuery(id=str(e.n), from_user=User(id=uid, is_bot=False, first_name="X"), chat_instance="c",
                          message=shown, data=data)
    await e.dp.feed_update(e.bot, Update(update_id=e.n, callback_query=query))


async def press_under(e, uid, sent, data):
    """The button `data` under the bot's message `sent` (its text and keyboard) in uid's private chat; the edit."""
    e.session.responses.setdefault("EditMessageText", True)
    e.n += 1
    shown = Message(message_id=e.n, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=Chat(id=uid, type="private"),
                    from_user=User(id=1, is_bot=True, first_name="bot"), text=sent.text,
                    reply_markup=sent.reply_markup)
    query = CallbackQuery(id=str(e.n), from_user=User(id=uid, is_bot=False, first_name="X"), chat_instance="c",
                          message=shown, data=data)
    await e.dp.feed_update(e.bot, Update(update_id=e.n, callback_query=query))
    edits = [m for m in e.session.calls if type(m).__name__ == "EditMessageText"]
    return edits[-1] if edits else None


async def full_help(e, uid):
    """/help, then «Все команды» under it — the full map of before, in the same message."""
    from planner.bot.handlers_core import HELP_ALL

    e.n += 1
    await e.dp.feed_update(e.bot, Update(update_id=e.n, message=dm(uid, "/help", e.n)))
    return (await press_under(e, uid, to(e, uid)[-1], HELP_ALL)).text


def to(e, chat):
    return [m for m in e.session.sends() if m.chat_id == chat]


def texts(e, chat):
    return [getattr(m, "text", None) or getattr(m, "caption", None) or "" for m in to(e, chat)]


def buttons(m):
    return [b.callback_data for row in (m.reply_markup.inline_keyboard if m.reply_markup else []) for b in row]


async def let_in(e, uid=UID, *, app=False):
    """/start, «Пустить», «Согласен»: under the terms in the chat, or in the Mini App (app: no message under the tap,
    as /api/consent does it — the setup is open until «Готово»)."""
    await say(e, uid, "/start")
    await press(e, OWNER, f"acc:ok:{uid}")
    if app:
        await e.access.outsider_button(uid, "acc:yes", None)
    else:
        await press(e, uid, "acc:yes")
    return e.ctx.tenants.get(uid)


# --- app.start_access itself: the tests above rebuild its wiring (make_access) ---

async def test_start_access_opens_the_common_base_and_a_guest_with_the_guest_packs(db, clock, tmp_path):
    from planner.app import start_access
    from planner.features import load_features

    e = await started(await live_env(db, clock, data_dir=str(tmp_path), features=load_features()))
    await start_access(e.ctx, e.bot)
    e.access = e.ctx.access
    try:
        assert e.access.loaded and (tmp_path / acc.COMMON_DB).exists()
        assert await e.access.member(UID) is None and e.session.named("GetChatMember") == []  # no groupmates' chat
        t = await let_in(e)  # through its own open_tenant
        assert t is not None and t.owner.id == UID and t.db is not e.ctx.db
        assert {f.name for f in t.features} == set(installed(
            "praise", "media", "proactive", "markets", "schedule", "study", "coach", "mycal", "forum", "board",
            "phrase", "sport"))
        assert t.db.path == person_layout(e.ctx.settings, UID).db and user_dir(tmp_path, UID).exists()
    finally:
        await stopped(e)


async def test_polling_starts_before_the_guests_come_up_and_a_guest_meanwhile_hears_it(db, clock, tmp_path,
                                                                                         monkeypatch):
    """start_access loads the table and returns; the people's contexts open in the
    background task it hands back, so the owner's polling never waits for them. A guest writing before his context
    is up hears «секунду» (his message is not taken: a wait in the middleware would outlive his button's query)."""
    import planner.app as app

    e = await started(await live_env(db, clock, data_dir=str(tmp_path)))
    common = Database(str(tmp_path / acc.COMMON_DB), core=False)
    await common.connect()
    repo = UsersRepo(common)
    await repo.setup()
    for uid in (UID, UID2):
        await repo.request(uid, "Гость", None, clock.now())
        await repo.decide(uid, "approved", OWNER, clock.now())
        await repo.consent(uid, clock.now())
    await common.close()
    events: list[str] = []
    gate = asyncio.Event()
    real = app.build_tenant

    async def build_tenant(main, uid, **kw):
        events.append(f"open {uid}")
        await gate.wait()
        return await real(main, uid, **kw)

    monkeypatch.setattr(app, "build_tenant", build_tenant)
    people = await asyncio.wait_for(app.start_access(e.ctx, e.bot), 5)  # it must not wait for the people
    e.access = e.ctx.access
    try:
        events.append("polling")  # main() starts polling right after start_access
        await asyncio.sleep(0)
        assert e.access.loaded and e.access.starting == {UID, UID2}
        await say(e, UID, "привет")
        assert texts(e, UID) == [said(acc.STARTING)]
        gate.set()
        await people
        assert events == ["polling", f"open {UID}", f"open {UID2}"]
        assert e.ctx.tenants.get(UID) is not None and e.ctx.tenants.get(UID2) is not None
        assert e.access.starting == set()
    finally:
        await stopped(e)


@pytest.mark.parametrize(("status", "member"), [("member", True), ("administrator", True), ("restricted", True),
                                                 ("left", False), ("kicked", False)])
async def test_start_access_asks_the_groupmates_chat_who_is_in_it(db, clock, tmp_path, status, member):
    from aiogram.types import ChatMemberAdministrator, ChatMemberBanned, ChatMemberLeft, ChatMemberMember
    from aiogram.types import ChatMemberRestricted

    from planner.app import start_access

    user = User(id=UID, is_bot=False, first_name="X")
    found = {"member": lambda: ChatMemberMember(user=user),  # member() reads the status only: the rights of an
             "administrator": lambda: ChatMemberAdministrator.model_construct(user=user),  # admin or a restricted
             "restricted": lambda: ChatMemberRestricted.model_construct(user=user),  # one are left out
             "left": lambda: ChatMemberLeft(user=user),
             "kicked": lambda: ChatMemberBanned(user=user, until_date=0)}[status]()
    assert found.status == status
    e = await started(await live_env(db, clock, data_dir=str(tmp_path), group_chat_id=-100777))
    e.session.responses["GetChatMember"] = found
    await start_access(e.ctx, e.bot)
    e.access = e.ctx.access
    try:
        assert await e.access.member(UID) is member
        (asked,) = e.session.named("GetChatMember")
        assert asked.chat_id == -100777 and asked.user_id == UID
    finally:
        await stopped(e)


# --- the request ---

async def test_a_stranger_gets_only_the_receipt_and_the_owner_a_card(env):
    await env.ctx.items.insert(Item(type=ItemType.TASK, title=MARK, topic="summary", status=ItemStatus.ACTIVE))
    await say(env, UID, "/start")
    await say(env, UID, "что у Ани в плане?")
    assert texts(env, UID) == [said(acc.REQUEST_SENT)]  # the second message is throttled: nothing else
    assert env.llm.calls == []  # no model for a stranger
    (card,) = to(env, OWNER)
    assert "Гость" in card.text and "@mate" in card.text and f"<code>{UID}</code>" in card.text
    assert "в беседе группы: да" in card.text
    assert buttons(card) == [f"acc:ok:{UID}", f"acc:no:{UID}", f"acc:ban:{UID}"]
    assert env.access.users[UID].status == "pending"
    assert await UsersRepo(env.access.repo.db).get(UID) is not None


async def test_anything_but_start_is_a_hint_and_no_request(env):
    await say(env, UID, "привет")
    assert texts(env, UID) == [acc.ASK_START] and UID not in env.access.users and to(env, OWNER) == []


async def test_a_repeated_start_is_already_with_the_owner(env):
    await say(env, UID, "/start")
    env.access.monotonic = lambda: 10**9  # past the throttle
    await say(env, UID, "/start")
    assert texts(env, UID) == [said(acc.REQUEST_SENT), said(acc.ALREADY)] and len(to(env, OWNER)) == 1


async def test_bots_never_request(env):
    env.n += 1
    msg = Message(message_id=1, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=Chat(id=UID, type="private"),
                  from_user=User(id=UID, is_bot=True, first_name="b"), text="/start")
    await env.dp.feed_update(env.bot, Update(update_id=env.n, message=msg))
    assert env.session.sends() == [] and UID not in env.access.users


async def test_a_start_in_the_groupmates_chat_is_no_request(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path), group_chat_id=-100777))
    await make_access(e, tmp_path)
    try:
        group = Message(message_id=1, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC),
                        chat=Chat(id=-100777, type="supergroup"),
                        from_user=User(id=UID, is_bot=False, first_name="B"), text="/start")
        await e.dp.feed_update(e.bot, Update(update_id=1, message=group))
        assert UID not in e.access.users
    finally:
        await stopped(e)


async def test_open_and_daily_request_limits(env, clock):
    for n in range(acc.OPEN_MAX):
        await say(env, UID + 10 + n, "/start")
    await say(env, UID, "/start")
    assert texts(env, UID) == [acc.CLOSED] and UID not in env.access.users
    assert len(to(env, OWNER)) == acc.OPEN_MAX
    clock.set(clock.now() + timedelta(days=1))
    await env.access.daily()
    assert any("отброшено заявок" in (m.text or "") and ": 1 " in m.text for m in env.session.sends())


async def test_the_daily_request_limit_counts_the_answered_ones_too(env, clock):
    for n in range(acc.DAILY_MAX):  # the owner answers each at once: never OPEN_MAX waiting
        await say(env, UID + 10 + n, "/start")
        await press(env, OWNER, f"acc:no:{UID + 10 + n}")
    assert sum(1 for u in env.access.users.values() if u.status == "pending") == 0
    await say(env, UID, "/start")
    assert texts(env, UID) == [acc.CLOSED] and UID not in env.access.users
    assert len([m for m in to(env, OWNER) if "Заявка в планер" in (m.text or "")]) == acc.DAILY_MAX
    clock.set(clock.now() + timedelta(days=1))  # a new day: room again
    await say(env, UID, "/start")
    assert env.access.users[UID].status == "pending" and texts(env, UID)[-1] == said(acc.REQUEST_SENT)


# --- the owner's buttons ---

async def test_only_the_owner_decides(env):
    await say(env, UID, "/start")
    await press(env, UID, f"acc:ok:{UID}")  # the card forwarded to him: his own press is nothing
    await press(env, UID2, f"acc:ok:{UID}")
    assert env.access.users[UID].status == "pending" and texts(env, UID) == [said(acc.REQUEST_SENT)]


async def test_let_in_then_consent_starts_his_planner(env):
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    consent = to(env, UID)[-1]
    assert consent.text == said(acc.LET_IN_NO_APP) and buttons(consent) == [acc.HERE]  # the short line, no address here
    edited = env.session.named("EditMessageText")[-1]
    assert edited.chat_id == OWNER and "✅ пустил" in edited.text
    await say(env, UID, "запиши дз")  # before «Согласен» only the consent again (throttled here)
    assert env.ctx.tenants.get(UID) is None and env.llm.calls == []
    await press(env, UID, "acc:yes")
    t = env.ctx.tenants.get(UID)
    assert t is not None and t.access is env.access and env.access.users[UID].active
    # consent in the chat is no setup — one welcome with the summary of the defaults; no onboarding step asked
    assert texts(env, UID)[-1].startswith("Готово, это твой планер.\nНастроил: имя Гость · утро в 10:00.\n")
    assert env.welcome.steps == [] and env.welcome.mornings == []  # no deeds yet: no first morning
    assert f"{UID}:core.reminders" in {j.id for j in env.sched.sched.get_jobs()}
    assert {m.chat_id for m in env.session.sends()} == {OWNER, UID, CHAT}  # CHAT: «согласился» in his «бот»


async def test_reject_is_30_days_of_silence_then_a_new_request(env, clock):
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:no:{UID}")
    assert texts(env, UID)[-1] == said(acc.REJECTED)
    before = len(env.session.sends())
    await say(env, UID, "/start")
    assert len(env.session.sends()) == before
    clock.set(clock.now() + timedelta(days=acc.REJECT_DAYS, hours=1))
    await say(env, UID, "/start")
    assert texts(env, UID)[-1] == said(acc.REQUEST_SENT) and env.access.users[UID].status == "pending"


async def test_forever_tells_him_nothing(env, clock):
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ban:{UID}")
    clock.set(clock.now() + timedelta(days=400))
    await say(env, UID, "/start")
    assert texts(env, UID) == [said(acc.REQUEST_SENT)]


async def test_no_place_left(env):
    await env.ctx.kv.set("max_users", 2)  # the owner and one more
    await let_in(env, UID)
    await say(env, UID2, "/start")
    card = to(env, OWNER)[-1]
    assert f"acc:full:{UID2}" in buttons(card) and f"acc:ok:{UID2}" not in buttons(card)
    assert await env.access.decide(UID2, "ok") == (None, acc.NO_PLACE)


# --- revoking, the person's own exit ---

async def test_revoke_closes_him_at_once_and_his_folder_30_days_later(env, clock):
    t = await let_in(env)
    await t.items.insert(Item(type=ItemType.TASK, title="его дело", topic="private", status=ItemStatus.ACTIVE))
    await press(env, OWNER, f"acc:rv:{UID}")
    assert env.ctx.tenants.get(UID) is None
    assert not [j for j in env.sched.sched.get_jobs() if j.id.startswith(f"{UID}:")]
    assert said(acc.REVOKED) in texts(env, UID) and env.session.named("SendDocument")[-1].chat_id == UID
    before = len(env.session.sends())
    await say(env, UID, "эй")
    await say(env, UID, "/start")
    assert len(env.session.sends()) == before  # blocked: silence
    folder = user_dir(env.tmp, UID)
    clock.set(clock.now() + timedelta(days=acc.KEEP_DAYS - 1))
    await env.access.daily()
    assert folder.exists()
    clock.set(clock.now() + timedelta(days=2))
    await env.access.daily()
    assert not folder.exists() and env.access.users[UID].status == "blocked"


async def test_unblock_within_30_days_brings_everything_back(env):
    t = await let_in(env)
    await t.items.insert(Item(type=ItemType.TASK, title="его дело", topic="private", status=ItemStatus.ACTIVE))
    await env.access.revoke(UID, wipe=False)
    assert await env.access.unblock(UID) == "вернул"
    back = env.ctx.tenants.get(UID)
    assert back is not None and "его дело" in [i.title for i in await back.items.open_items()]
    assert texts(env, UID)[-1] == said(acc.RESTORED)


async def test_revoke_and_wipe_needs_a_yes(env):
    await let_in(env)
    folder = user_dir(env.tmp, UID)
    await press(env, OWNER, f"acc:wp:{UID}")
    assert folder.exists() and env.ctx.tenants.get(UID) is not None
    assert buttons(to(env, OWNER)[-1]) == [f"acc:wpy:{UID}", f"acc:wpn:{UID}"]
    await press(env, OWNER, f"acc:wpy:{UID}")
    assert not folder.exists() and env.ctx.tenants.get(UID) is None
    assert texts(env, UID)[-1] == said(acc.WIPED)


async def test_forget_removes_him_and_he_may_ask_again(env):
    await let_in(env)
    await say(env, UID, "/forget")
    assert buttons(to(env, UID)[-1]) == ["acc:fg", "acc:fgno"]
    assert user_dir(env.tmp, UID).exists()
    await press(env, UID, "acc:fg")
    assert not user_dir(env.tmp, UID).exists() and UID not in env.access.users
    assert env.ctx.tenants.get(UID) is None and await env.access.repo.get(UID) is None
    env.access.monotonic = lambda: 10**9  # past the throttle
    await say(env, UID, "/start")
    assert texts(env, UID)[-1] == said(acc.REQUEST_SENT)


async def test_export_is_his_base(env):
    t = await let_in(env)
    await t.items.insert(Item(type=ItemType.TASK, title="его дело", topic="private", status=ItemStatus.ACTIVE))
    await say(env, UID, "/export")
    (doc,) = env.session.named("SendDocument")
    assert doc.chat_id == UID
    with zipfile.ZipFile(io.BytesIO(await env.access.export(UID))) as archive:
        assert DB_NAME in archive.namelist()


async def test_the_owner_s_folder_is_never_wiped(env):
    with pytest.raises(ValueError):
        await env.access._wipe(OWNER)


async def test_owner_only_commands_and_his_help(env):
    await let_in(env)
    await say(env, UID, "/users")
    assert texts(env, UID)[-1] == "эта команда пока только у владельца бота"
    full = await full_help(env, UID)
    assert "/forget" in full and "/users" not in full
    await say(env, OWNER, "/users")
    view = to(env, OWNER)[-1]
    assert "Гость" in view.text and f"acc:rv:{UID}" in buttons(view)


# --- start and the daily job ---

async def test_after_a_restart_active_people_are_back_and_old_guests_are_requests(db, clock, tmp_path):
    e = await started(await live_env(db, clock, data_dir=str(tmp_path), allowed_users=f"{UID2}, {OWNER}"))
    common = Database(str(tmp_path / acc.COMMON_DB), core=False)
    await common.connect()
    repo = UsersRepo(common)
    await repo.setup()
    await repo.request(UID, "Гость", None, clock.now())
    await repo.decide(UID, "approved", OWNER, clock.now())
    await repo.consent(UID, clock.now())
    await common.close()
    await make_access(e, tmp_path)
    try:
        assert e.ctx.tenants.get(UID) is not None
        assert e.access.users[UID2].status == "pending" and e.ctx.tenants.get(UID2) is None
        (card,) = to(e, OWNER)
        assert "ALLOWED_USERS" in card.text and OWNER not in e.access.users
    finally:
        await stopped(e)


async def test_inactive_people_are_warned_then_removed(env, clock):
    await let_in(env)
    folder = user_dir(env.tmp, UID)
    clock.set(clock.now() + timedelta(days=acc.INACTIVE_DAYS - acc.WARN_BEFORE))
    await env.access.daily()
    assert texts(env, UID)[-1] == acc.INACTIVE_WARNING and folder.exists()
    clock.set(clock.now() + timedelta(days=acc.WARN_BEFORE))
    await env.access.daily()
    assert not folder.exists() and UID not in env.access.users and env.ctx.tenants.get(UID) is None
    assert texts(env, UID)[-1] == acc.INACTIVE_GONE


async def test_a_message_after_the_warning_keeps_him(env, clock):
    await let_in(env)
    clock.set(clock.now() + timedelta(days=acc.INACTIVE_DAYS - acc.WARN_BEFORE))
    await env.access.daily()
    await say(env, UID, "/help")
    clock.set(clock.now() + timedelta(days=acc.WARN_BEFORE))
    await env.access.daily()
    assert user_dir(env.tmp, UID).exists() and env.ctx.tenants.get(UID) is not None


async def test_a_double_tap_on_consent_starts_him_once(env):
    import asyncio

    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    await asyncio.gather(env.access.outsider_button(UID, "acc:yes", None),
                         env.access.outsider_button(UID, "acc:yes", None))
    assert env.ctx.tenants.get(UID) is not None and len(env.tenant_llms) == 1
    assert texts(env, UID).count(WELCOME.replace("{time}", "10:00")) == 1 and said(acc.BROKEN) not in texts(env, UID)


async def test_revoking_someone_who_never_agreed_tells_him_nothing(env):
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    sent = len(to(env, UID))
    assert await env.access.revoke(UID, wipe=False) == "отозвал: он ещё не начинал"
    assert len(to(env, UID)) == sent and env.session.named("SendDocument") == []
    assert env.access.users[UID].status == "blocked" and env.access.users[UID].revoked_at is None


async def test_users_survives_a_request_arriving_mid_list(env):
    t = await let_in(env)
    real = t.usage.tokens_between

    async def slow(start, end):
        await say(env, UID2, "/start")  # a stranger's /start lands while /users is being built
        return await real(start, end)

    t.usage.tokens_between = slow
    text, _ = await env.access.users_view()
    assert "в планере" in text


async def test_a_double_tap_on_unblock_starts_him_once(env):
    import asyncio

    await let_in(env)
    await env.access.revoke(UID, wipe=False)
    await asyncio.gather(env.access.unblock(UID), env.access.unblock(UID))
    assert env.ctx.tenants.get(UID) is not None and len(env.tenant_llms) == 2
    assert not [s for s in texts(env, OWNER) if "не запустился" in s]
    assert texts(env, UID).count(said(acc.RESTORED)) == 1


async def test_a_double_tap_on_revoke_tells_him_once(env):
    import asyncio

    await let_in(env)
    await asyncio.gather(env.access.revoke(UID, wipe=False), env.access.revoke(UID, wipe=False))
    assert texts(env, UID).count(said(acc.REVOKED)) == 1 and len(env.session.named("SendDocument")) == 1


# --- smaller races and edge cases ---

async def test_a_pending_request_in_users_has_its_own_buttons(env):
    """A card that never reaches the owner does not leave a request without a decision holding a place."""
    await say(env, UID, "/start")
    text, markup = await env.access.users_view()
    data = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert data == [f"acc:ok:{UID}", f"acc:no:{UID}", f"acc:ban:{UID}"]
    await press(env, OWNER, f"acc:ok:{UID}", text=text)  # from the list: the list is redrawn, not turned into a card
    assert env.access.users[UID].status == "approved"


async def test_two_approvals_at_once_do_not_exceed_max_users(env):
    """The places are a shared count: a lock per person is not enough."""
    await env.ctx.kv.set("max_users", 2)  # the owner and one more
    await say(env, UID, "/start")
    await say(env, UID2, "/start")
    await asyncio.gather(env.access.decide(UID, "ok"), env.access.decide(UID2, "ok"))
    assert sorted(u.status for u in env.access.users.values()) == ["approved", "pending"]


async def test_two_starts_at_once_are_one_request(env):
    """Two quick /start make one card: the throttle is set before any await."""
    await asyncio.gather(say(env, UID, "/start"), say(env, UID, "/start"))
    assert len(to(env, OWNER)) == 1 and env.access.users[UID].status == "pending"


async def test_removing_a_tenant_waits_for_his_running_work(env):
    """The base is not closed under a running job or handler of his."""
    t = await let_in(env)
    started, release = asyncio.Event(), asyncio.Event()

    async def work() -> str | None:
        started.set()
        await release.wait()
        return await t.kv.get("x")  # "Database is not connected" when the base is already closed

    task = asyncio.create_task(t.inflight.run(work()))
    await started.wait()
    removing = asyncio.create_task(env.ctx.tenants.remove(UID))
    await asyncio.sleep(0.05)
    assert not removing.done()
    release.set()
    assert await task is None
    await removing


async def test_an_old_agree_button_of_an_active_person_is_answered(env):
    """«Согласен» pressed again by an active person is answered, the button does not spin."""
    await let_in(env)
    before = len(env.session.named("AnswerCallbackQuery"))
    sent = len(env.session.sends())
    await press(env, UID, "acc:yes")
    assert len(env.session.named("AnswerCallbackQuery")) == before + 1 and len(env.session.sends()) == sent


# --- removing a person while his update runs -------------------------------------------------------------------------

async def test_tenant_handler_is_in_his_inflight(env):
    """Tenants.remove waits on his registry: his update's handler must be in it, not only in the owner's."""
    t = await let_in(env)
    seen_in = {}
    orig = env.access.seen

    async def spy(uid):
        task = asyncio.current_task()
        seen_in["his"] = task in t.inflight._tasks
        seen_in["root"] = task in env.ctx.inflight._tasks
        await orig(uid)

    env.access.seen = spy
    await say(env, UID, "/help")
    assert seen_in == {"his": True, "root": True}


async def test_seen_refresh_does_not_undo_a_revoke(env):
    await let_in(env)
    env.access._seen.clear()
    real_get = env.access.repo.get
    got, go = asyncio.Event(), asyncio.Event()

    async def slow_get(uid):
        row = await real_get(uid)
        got.set()
        await go.wait()
        return row

    env.access.repo.get = slow_get
    seeing = asyncio.create_task(env.access.seen(UID))
    await got.wait()
    env.access.repo.get = real_get
    await env.access.revoke(UID, wipe=False)
    go.set()
    await seeing
    assert env.access.users[UID].status == "blocked", "memory says approved again, the base says blocked"


# --- unblocking against the cleanup ----------------------------------------------------------------------------------

async def test_a_failed_wipe_is_not_told_as_done(env, monkeypatch):
    await let_in(env)

    def broken(path, *args, **kwargs):
        raise OSError("busy")

    monkeypatch.setattr(acc.shutil, "rmtree", broken)
    answer = await env.access.revoke(UID, wipe=True)
    assert answer != "отозвал и стёр" and env.access.users[UID].revoked_at is not None
    assert said(acc.WIPED) not in texts(env, UID)
    assert texts(env, UID)[-1] == said(acc.REVOKED)  # still told the door is closed


async def test_the_30_day_wipe_waits_for_his_lock_and_reads_his_row_again(env):
    """«Разблокировать» in the same second as the daily cleanup: the folder of a person let back in stays."""
    await let_in(env)
    await env.access.revoke(UID, wipe=False)
    env.clock.set(env.clock.now() + timedelta(days=acc.KEEP_DAYS + 1))
    async with env.access._lock(UID):
        daily = asyncio.create_task(env.access.daily())
        await asyncio.sleep(0.01)
        await env.access._unblock(UID)  # his folder is back in use
    await daily
    assert env.access.users[UID].status == "approved" and env.access._folder(UID).exists()


# --- the owner's name is a setting: his pack has it, anyone else's is blank ---

async def test_the_texts_say_the_owner_s_name_or_the_owner(env):
    await env.ctx.kv.set("owner_name", "Аня")
    await say(env, UID, "/start")
    assert texts(env, UID) == [
        "Это планер в Telegram: пишешь дела, сроки и кидаешь фото своими словами — он раскладывает по дням и "
        "напоминает.\n\nВход по заявке. Я её отправил: пустит Аня — напишу сюда."]
    await env.ctx.kv.set("owner_name", "")
    assert acc.named(acc.REVOKED, "").startswith("Владелец закрыл доступ")
    assert acc.named(acc.REQUEST_SENT, "").endswith("Я её отправил: пустит владелец — напишу сюда.")
    assert acc.named(acc.ALREADY, "") == "Заявка уже ушла. Напишу, когда владелец пустит."


# --- a stranger's /start is one message of two paragraphs, the repeat is one line ---

def test_the_request_receipt_is_two_paragraphs_and_the_repeat_one_line():
    first, second = acc.REQUEST_SENT.split("\n\n")
    assert first.startswith("Это планер в Telegram") and second.startswith("Вход по заявке.")
    assert "\n" not in first and "\n" not in second and "\n" not in acc.ALREADY


async def test_after_the_repeat_line_more_starts_get_silence(env):
    await say(env, UID, "/start")
    env.access.monotonic = lambda: 10**9  # past the throttle
    await say(env, UID, "/start")
    await say(env, UID, "/start")
    await say(env, UID, "ну что?")
    assert texts(env, UID) == [said(acc.REQUEST_SENT), said(acc.ALREADY)]


# --- the warm consent, «Подробнее» with the full one; each claim is tied to code ---

def test_the_short_consent_is_the_warm_text_and_the_full_one_bolds_one_word_per_point():
    lines = model_terms.fill(acc.CONSENT, ["anthropic"]).split("\n")
    assert lines[2:8] == [
        "• Твои дела живут в отдельной базе, только твоей.",
        "• {owner} в неё не заходит — а если откроет для починки, ты увидишь это сам, с причиной.",
        "• Тексты и фото разбирает Claude (Anthropic, США): на них не учат модели, хранят до 30 дней.",
        acc.CONSENT_POINTS[3], acc.CONSENT_POINTS[4],  # «Счётчики» and the caps: tests/test_access_terms.py
        "• Удалить всё — /forget (копии станут нечитаемыми за 14 дней; имя, @ник и id в копиях "
        "общей базы — до шести месяцев), забрать копию — /export."]
    points = [line for line in acc.CONSENT_FULL.split("\n") if line.startswith("• ")]
    labels = [re.match(r"• <b>([^.<]+)\.</b> \S", p) for p in points]
    assert [m.group(1) if m else None for m in labels] == ["Сервер", "Модель", "Счётчики", "Фото и файлы", "Удаление"]
    for text in (acc.CONSENT, acc.CONSENT_FULL):
        assert text.endswith("Согласен — жми кнопку, без неё бот молчит.")
    assert acc.AGREED.startswith(acc.CONSENT.rsplit("\n\n", 1)[0]) and acc.AGREED.endswith("✅ согласен")


@pytest.mark.parametrize("words", ["никто не видит", "зашифрован", "конфиденциальн", "до полугода", "GigaChat",
                                   "Vercel", "полностью"])
def test_the_consent_promises_nothing_the_code_does_not_keep(words):
    for text in (acc.CONSENT, acc.CONSENT_FULL, acc.FORGET_ASK):
        assert words.casefold() not in text.casefold()


def test_the_full_consent_keeps_the_owners_word_and_cloudflare():
    full = model_terms.fill(acc.CONSENT_FULL, ["anthropic"])
    assert "гарантия, что не читает, — его слово" in full and "обойти его технически можно" in full
    assert "Cloudflare" in full and "Тексты, фото и файлы" in full


async def test_more_shows_the_full_text_in_the_same_message_and_agree_works_after_it(env):
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    consent = to(env, UID)[-1]
    edited = await press_under(env, UID, consent, acc.MORE)  # an edit of the message pressed, not a new one
    assert edited is not None and edited.chat_id == UID and to(env, UID)[-1] is consent
    assert edited.text == said(acc.CONSENT_FULL) and buttons(edited) == ["acc:yes"]
    assert env.ctx.tenants.get(UID) is None and env.access.users[UID].consent_at is None  # reading is not agreeing
    await press_under(env, UID, consent, "acc:yes")
    assert env.ctx.tenants.get(UID) is not None


async def test_agree_works_without_opening_more(env):
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    await press(env, UID, "acc:yes")
    assert env.ctx.tenants.get(UID) is not None and env.access.users[UID].active


async def test_the_consents_id_is_kept_until_he_agrees_or_is_turned_away(env):
    """«Согласен» in the Mini App has no message under it, so the consent's id is kept from its sending (the
    newest copy's); agreeing or a revoke before it forgets the id — nothing of the next request deletes a consent."""
    await say(env, UID, "/start")
    await press(env, OWNER, f"acc:ok:{UID}")
    first = await env.access.repo.request_line(UID)
    assert first is not None
    env.access._told.clear()  # past the throttle: his word before «Согласен» brings the consent again
    await say(env, UID, "запиши дз")
    assert texts(env, UID)[-1] == said(acc.LET_IN_NO_APP)  # the short «пустили», no address in this env
    second = await env.access.repo.request_line(UID)
    assert second is not None and second != first  # the copy before it is deleted (tests/test_access_letin.py)
    await press(env, UID, "acc:yes")
    assert await env.access.repo.request_line(UID) is None
    await say(env, UID2, "/start")
    await press(env, OWNER, f"acc:ok:{UID2}")
    assert await env.access.revoke(UID2, wipe=False) == "отозвал: он ещё не начинал"
    assert await env.access.repo.request_line(UID2) is None


def test_owner_name_is_a_short_line():
    from planner.settings import validate_setting

    assert validate_setting("owner_name", "  Аня ") == "Аня"
    with pytest.raises(ValueError):
        validate_setting("owner_name", "x" * 40)


# --- the owner hears of the consent; the export has a readable plan ---

async def test_the_owner_gets_one_line_when_he_agrees(env):
    await let_in(env)
    lines = [t for t in texts(env, CHAT) if "согласился" in t]
    assert len(lines) == 1 and "Гость" in lines[0] and "@mate" in lines[0]


async def test_export_has_his_plan_as_text_next_to_the_base(env):
    from datetime import datetime as dt
    from zoneinfo import ZoneInfo

    t = await let_in(env)
    when = dt(2026, 10, 20, 15, 0, tzinfo=ZoneInfo("Europe/Moscow"))
    await t.items.insert(Item(type=ItemType.TASK, title="стоматолог", topic="summary", status=ItemStatus.ACTIVE,
                              start_at=when))
    await t.items.insert(Item(type=ItemType.TASK, title="купить кабель", topic="summary", status=ItemStatus.DONE))
    await t.items.insert(Item(type=ItemType.NOTE, title="идея подарка", topic="me", status=ItemStatus.ACTIVE))
    with zipfile.ZipFile(io.BytesIO(await env.access.export(UID))) as archive:
        assert DB_NAME in archive.namelist() and "plan.md" in archive.namelist()
        plan = archive.read("plan.md").decode()
    assert "20.10.2026 15:00 стоматолог\n" in plan and "идея подарка · me" in plan  # his plan itself: no label
    assert "summary" not in plan
    assert plan.index("стоматолог") < plan.index("купить кабель")  # the open first, then the done


# --- the consent says what the scripts and the housekeeping keep ---

def test_the_consent_and_the_forget_question_tell_the_truth_about_copies_and_terms():
    from planner.services import housekeeping

    root = Path(__file__).resolve().parent.parent
    local = re.search(r"BACKUP_KEEP_DAYS:-(\d+)", (root / "deploy/localbackup.sh").read_text(encoding="utf-8"))
    offsite = (root / "deploy/offsite_backup.sh").read_text(encoding="utf-8")
    keys = re.search(r"--host dayilik-keys --group-by host --keep-within (\d+)d", offsite)
    assert local is not None and keys is not None
    # «14 дней»: local copies go, and the keys that open the sealed copies anywhere go too
    assert (int(local.group(1)), int(keys.group(1))) == (14, 14)
    assert "копии станут нечитаемыми за 14 дней" in acc.CONSENT
    assert "копии на сервере и вне его через 14 дней становятся нечитаемыми" in acc.CONSENT_FULL
    assert "Копии на сервере и вне его через 14 дней станут нечитаемыми" in acc.FORGET_ASK
    # the names stand in the shared base, which is not sealed: as long as the off-site set is kept
    assert "--host dayilik --group-by host --keep-daily 7 --keep-weekly 4 --keep-monthly 6" in offsite
    for text in (acc.CONSENT, acc.CONSENT_FULL, acc.FORGET_ASK):
        assert "имя, @ник и id" in text.lower() and "до шести месяцев" in text
    # the receipt with the message 90 days, the lines for edits 30, the dialog a day
    assert (housekeeping.CAPTURES.days, housekeeping.PERSON_LINES.days, housekeeping.GUEST_TURNS.days) == (90, 30, 1)
    assert "Текст твоего сообщения бот хранит в квитанции 90 дней" in acc.CONSENT_FULL
    assert "строки для правок 30 дней и разговор за сутки" in acc.CONSENT_FULL


def test_the_consent_says_a_look_is_seen_and_the_code_logs_it():
    """«ты увидишь это сам, с причиной»: peek.sh writes his access_log row before the query, the bot tells him."""
    from planner.services import access_log

    peek = (Path(__file__).resolve().parent.parent / "deploy/peek.sh").read_text(encoding="utf-8")
    assert peek.index('"$db" "$row"') < peek.index('"$db" "$sql"')  # the row is written first, then the query
    assert callable(access_log.tell_all) and "с причиной" in acc.CONSENT


def test_on_claude_the_consent_says_its_terms_word_for_word():
    short, full = (model_terms.fill(text, ["anthropic"]) for text in (acc.CONSENT, acc.CONSENT_FULL))
    assert "• Тексты и фото разбирает Claude (Anthropic, США): на них не учат модели, хранят до 30 дней.\n" in short
    assert ("• <b>Модель.</b> Тексты, фото и файлы уходят в Claude (Anthropic, США) по его ключу: Anthropic не учит на "
            "них модели и хранит до 30 дней. Мини-приложение может идти через Cloudflare.\n") in full
    assert "GigaChat" not in short + full and "{model" not in short + full


@pytest.mark.parametrize("dotenv", [  # what stands in .env beside the key
    {"llm_order": "anthropic"}, {}, {"llm_order": "anthropic", "anthropic_base_url": ""}, {"anthropic_base_url": ""}])
def test_with_the_anthropic_key_alone_the_consent_is_the_one_of_claude(dotenv, clock):
    """However the order is written or left out, and with an empty address of a gateway."""
    settings = Settings.model_validate({"bot_token": "1:x", "owner_id": 1, "anthropic_api_key": "k", **dotenv})
    llm = build_llm(settings, cast(UsageRepo, None), clock)
    assert model_terms.readers(llm) == ["anthropic"]


@pytest.mark.parametrize(("providers", "who"), [
    (["gigachat"], "GigaChat (Сбер)"), (["openai"], "модель на сервере, который выбрал {owner}"),
    (["gateway"], "Claude через сервер, который выбрал {owner}"), (["other"], "other")])
def test_of_another_model_the_consent_says_the_name_and_no_terms(providers, who):
    for text in (acc.CONSENT_POINTS[2], acc.CONSENT_FULL):
        got = model_terms.fill(text, providers)
        assert f"{who}. {model_terms.UNKNOWN}" in got
        assert "Anthropic" not in got and "до 30 дней" not in got and "не учат" not in got


def test_a_fallback_is_named_and_only_the_known_terms_are_told():
    got = model_terms.short(["anthropic", "gigachat"])
    assert "Claude (Anthropic, США), а при сбое — GigaChat (Сбер)." in got
    assert "Anthropic не учит на них модели и хранит до 30 дней. Про остальных" in got
    assert model_terms.fill("• {model}", []) == "• Языковая модель не подключена."


async def test_the_bot_fills_the_model_it_really_uses(env):
    llm = env.ctx.llm
    assert "GigaChat (Сбер)" in await env.access.named_text(acc.CONSENT)
    llm.providers["anthropic"], llm.paid_order = SimpleNamespace(base_url=None), ["anthropic"]
    assert "Claude (Anthropic, США): на них не учат" in await env.access.named_text(acc.CONSENT)
    llm.providers["anthropic"].base_url = "https://gateway.example.org"
    got = await env.access.named_text(acc.CONSENT_FULL)
    assert f"Claude через сервер, который выбрал {NAME}. {model_terms.UNKNOWN}" in got and "до 30 дней" not in got


# --- /users as the owner reads it, word for word (the Mini App's «Люди» shares its counting) ---

UID3 = 5550003
UID4 = 5550004


async def four_people(e):
    """In with tokens this month, waiting, revoked with his data kept, rejected — one of each, made-up names."""
    t = await let_in(e)
    await t.usage.add_tokens(e.ctx.clock.today(), "m", 12000, 345)
    await say(e, UID2, "/start", name="Сосед", username=None)
    await let_in(e, UID3)
    await e.access.revoke(UID3, wipe=False)
    await say(e, UID4, "/start", name="Кот", username="cat")
    await press(e, OWNER, f"acc:no:{UID4}")


SNAPSHOT = ("Свободных мест: 3 из 5 (с тобой)\n"
            "• <b>Гость</b> @mate — в планере с 16.10, 12k токенов за месяц\n"
            "   первая запись: нет\n"  # a guest who agreed and has written nothing yet
            "• <b>Сосед</b> — ждёт решения с 16.10\n"
            "• <b>Гость</b> @mate — отозван, данные ещё на месте\n"
            "🚫 заблокированы: 1")
SNAPSHOT_BUTTONS = [
    [("Отозвать Гость", f"acc:rv:{UID}"), ("…и стереть", f"acc:wp:{UID}")],
    [("Пустить Сосед", f"acc:ok:{UID2}"), ("Отклонить", f"acc:no:{UID2}"), ("🚫", f"acc:ban:{UID2}")],
    [("Разблокировать Гость", f"acc:ub:{UID3}")],
    [("Заблокированные (1)", "acc:bl:0")],
]


async def test_users_text_and_buttons_stay_as_they_were(env):
    await four_people(env)
    text, markup = await env.access.users_view()
    assert text == SNAPSHOT
    assert [[(b.text, b.callback_data) for b in row] for row in markup.inline_keyboard] == SNAPSHOT_BUTTONS
