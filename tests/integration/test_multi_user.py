"""Another person. His /start is a request card to the owner; «Пустить» and his «Согласен» start his
own context (his base, his model calls); he never sees the owner's data; once revoked, his updates are dropped."""

from planner.bot.dispatcher import build_dispatcher
from planner.bot.errors import GUEST_ERROR, error_text
from planner.context import build_tenant
from planner.db import Database
from planner.models import Item, ItemStatus, ItemType
from planner.scheduler import Scheduler
from planner.services import access as acc
from planner.services import hints
from planner.services.access import Access
from planner.storage import person_layout
from planner.tenants import Tenants
from planner.tg import BotMessenger
from tests.fakes import ScriptedLLM, installed, prod_guest_features
from tests.integration.harness import OWNER, Live, Script, buttons, news, private, says

UID = 5550001
SECRET = "СЕКРЕТ-ВЛАДЕЛЬЦА-42"


async def with_access(live: Live, tmp_path) -> Live:
    """app.start_access on the test's bases: data/common.db, every approved person's context on demand."""
    ctx = live.ctx
    await ctx.kv.set("owner_name", "Аня")
    ctx.tenants = Tenants(ctx)
    live.dp = build_dispatcher(ctx, ctx.tenants)
    ctx.scheduler = Scheduler(ctx)
    await ctx.scheduler.start([])
    common = Database(str(tmp_path / acc.COMMON_DB), core=False)
    await common.connect()
    live.guest_gpt = []

    async def open_tenant(uid: int):
        db = Database(person_layout(ctx.settings, uid).db)
        await db.connect()
        llm = ScriptedLLM(db, ctx.clock)
        live.guest_gpt.append(Script(llm).on("assistant", says("у тебя пока пусто")))
        # what app.start_access builds; the owner's ctx here has no features loaded, so not guest_features(ctx.features)
        return await build_tenant(ctx, uid, tg=BotMessenger(live.bot, uid), features=prod_guest_features(), db=db,
                                  llm=llm)

    async def in_group(uid: int) -> bool:
        return True

    ctx.access = Access(ctx, common, open_tenant=open_tenant, member=in_group)
    await ctx.access.load()
    return live


async def mate(live, text):
    return await live.say(text, chat=private(UID), thread=None, user=UID, name="Гость")


async def press_in(live, uid, data):
    await live.press(data, under=1, chat=private(uid), thread=None, user=uid)


async def test_a_request_consent_his_own_context_and_revoke(make_live, tmp_path):
    live = await with_access(await make_live(), tmp_path)
    await live.ctx.items.insert(Item(type=ItemType.TASK, title=SECRET, topic="summary", status=ItemStatus.ACTIVE))

    # the request: a receipt to him, a card with buttons to the owner, no model call
    await mate(live, "/start")
    assert live.api.texts(chat=UID) == [acc.named(acc.REQUEST_SENT, "Аня")]
    (card,) = live.api.sends(chat=OWNER)
    assert f"acc:ok:{UID}" in buttons(card) and live.gpt.asked() == []
    await mate(live, "что у Ани в плане?")
    assert len(live.api.sends(chat=UID)) == 1 and live.ctx.tenants.get(UID) is None

    # «Пустить», then his «Согласен»: his own context
    await press_in(live, OWNER, f"acc:ok:{UID}")
    consent = live.api.sends(chat=UID)[-1]
    assert buttons(consent) == ["acc:chat"] and live.ctx.tenants.get(UID) is None  # the short «пустили»
    await press_in(live, UID, "acc:yes")
    guest = live.ctx.tenants.get(UID)
    assert guest is not None and guest.db is not live.ctx.db and guest.owner.id == UID
    # the production list
    assert [f.name for f in guest.features] == installed(
        "praise", "media", "proactive", "markets", "schedule", "sport", "board", "study", "coach", "mycal", "forum",
        "phrase")

    # his chat runs on his base and his model; the owner's plan is nowhere in it
    (gpt,) = live.guest_gpt
    mark = live.api.mark()
    await mate(live, "что у меня в плане?")
    assert live.api.texts(chat=UID, since=mark) == ["у тебя пока пусто\n\n" + hints.FIRST_ANSWER]  # his first answer
    assert gpt.asked() == ["assistant"] and SECRET not in gpt.seen() and live.gpt.asked() == []
    gpt.on("assistant", news("купить хлеб", topic="private"))
    await mate(live, "купить хлеб")
    assert [i.title for i in await guest.items.open_items()] == ["купить хлеб"]
    assert live.api.texts(chat=UID)[-1] == "📌 купить хлеб\n\n" + hints.UNDATED  # no topic; his first, undated
    assert [i.title for i in await live.ctx.items.open_items()] == [SECRET]
    assert SECRET not in "\n".join(live.api.texts(chat=UID))
    await mate(live, "/status")  # the owner's command: refused, counted in his own base
    guest_usage = [(r["kind"], r["key"]) for r in await guest.db.fetchall("SELECT kind, key FROM usage_events")]
    assert ("command", "status") in guest_usage and ("capture", "recorded") in guest_usage
    assert ("command", "status") not in await live.usage()

    # a handler failing on his message: one line to the owner (the type only), one to him (no type: test_guest_edges)
    assert live.api.texts(chat=live.ctx.owner.chat_id) == ["✅ <b>Гость</b> согласился и начал в чате"]
    gpt.llm.fail = RuntimeError("купить молоко")
    mark = live.api.mark()
    await mate(live, "что у меня завтра?")
    assert live.api.texts(chat=live.ctx.owner.chat_id, since=mark) == [error_text("RuntimeError")]
    assert live.api.texts(chat=UID, since=mark) == [GUEST_ERROR]

    # revoked: his context closes, his updates are dropped
    await press_in(live, OWNER, f"acc:rv:{UID}")
    assert live.ctx.tenants.get(UID) is None
    mark, asked = live.api.mark(), len(gpt.asked())
    await mate(live, "купить молоко")
    await mate(live, "/start")
    await press_in(live, UID, "cap:1:undo")
    assert live.api.sends(since=mark) == [] and live.api.edits(since=mark) == []
    assert len(gpt.asked()) == asked and [i.title for i in await live.ctx.items.open_items()] == [SECRET]
