"""Another person's edges: what he is told when a handler of his fails,
what an unknown command and a media message of his get.

A guest here is built the way app.py builds one: the production list of his features (planner.packs.guest_features),
not the empty list the shared fixture of test_multi_user.py uses; his own base, his own scripted model."""

import io
import zipfile
from datetime import timedelta

from aiogram import F, Router
from aiogram.types import Audio, Chat, Document, Message, PhotoSize, Sticker, User, Video, VideoNote, Voice

from planner.bot.dispatcher import build_dispatcher
from planner.bot.errors import GUEST_ERROR, error_text
from planner.bot.handlers_messages import NO_MEDIA, UNKNOWN_COMMAND
from planner.context import build_tenant
from planner.db import Database
from planner.features import load_features
from planner.features.base import Feature
from planner.models import Item, ItemStatus, ItemType
from planner.packs import guest_features
from planner.scheduler import Scheduler
from planner.services import access as acc
from planner.services.access import Access, wizard
from planner.storage import person_layout, user_dir
from planner.tenants import Tenants
from planner.tg import BotMessenger
from tests.fakes import ScriptedLLM, installed
from tests.integration.harness import ITMO, OWNER, WHEN, Live, Script, buttons, news, private, says

UID = 5550001
SIS = 5550002
GROUP = -1009990001


async def guest_live(live: Live, tmp_path) -> Live:
    """The access wiring of app.start_access on the test's bases, every approved person with the production
    features of a guest and his own scripted model (`live.guest_gpt[uid]`)."""
    ctx = live.ctx
    await ctx.kv.set("owner_name", "Аня")
    ctx.tenants = Tenants(ctx)
    live.dp = build_dispatcher(ctx, ctx.tenants)
    ctx.scheduler = Scheduler(ctx)
    await ctx.scheduler.start([])
    common = Database(str(tmp_path / acc.COMMON_DB), core=False)
    await common.connect()
    live.guest_gpt = {}

    async def open_tenant(uid: int):
        db = Database(person_layout(ctx.settings, uid).db)
        await db.connect()
        llm = ScriptedLLM(db, ctx.clock)
        live.guest_gpt[uid] = Script(llm).on("assistant", says("у тебя пока пусто"))
        return await build_tenant(ctx, uid, tg=BotMessenger(live.bot, uid), features=guest_features(ctx.features),
                                  db=db, llm=llm)

    async def in_group(uid: int) -> bool:
        return True

    ctx.access = Access(ctx, common, open_tenant=open_tenant, member=in_group)
    await ctx.access.load()
    return live


async def admit(live: Live, uid: int):
    """His /start, the owner's «Пустить», his «Согласен» in the chat: his own context, the setup over at once (the
    defaults and his name from Telegram)."""
    await live.say("/start", chat=private(uid), thread=None, user=uid, name="Гость")
    await live.press(f"acc:ok:{uid}", under=1, chat=private(OWNER), thread=None, user=OWNER)
    await live.press("acc:yes", under=1, chat=private(uid), thread=None, user=uid)
    guest = live.ctx.tenants.get(uid)
    assert guest is not None and await guest.kv.get(wizard.WIZARD) == wizard.DONE
    return guest


async def say_as(live: Live, uid: int, text: str, **kw) -> Message:
    return await live.say(text, chat=private(uid), thread=None, user=uid, name="Гость", **kw)


async def press_as(live: Live, uid: int, data: str, *, under: int = 1) -> None:
    await live.press(data, under=under, chat=private(uid), thread=None, user=uid)


async def answer(live: Live, uid: int, cmd: str) -> str:
    """What his command got: the one reply in his chat."""
    mark = live.api.mark()
    await say_as(live, uid, cmd)
    (reply,) = live.api.texts(chat=uid, since=mark)
    return reply


async def full_help(live: Live, uid: int) -> str:
    """His full map: /help, then «Все команды» under it (the same message becomes the map of before)."""
    await say_as(live, uid, "/help")
    mark = live.api.mark()
    await live.press_label("Все команды", user=uid)
    (edit,) = live.api.edits(since=mark)
    return edit.text


async def test_guest_sees_error_line(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await admit(live, UID)
    gpt = live.guest_gpt[UID]
    owner_chat = live.ctx.owner.chat_id

    gpt.llm.fail = RuntimeError("купить молоко")
    mark = live.api.mark()
    await say_as(live, UID, "что у меня завтра?")
    assert live.api.texts(chat=UID, since=mark) == [GUEST_ERROR]  # one line, no text of his, no type
    assert live.api.texts(chat=owner_chat, since=mark) == [error_text("RuntimeError")]

    # the same type within the hour: neither of them is told again
    mark = live.api.mark()
    await say_as(live, UID, "что у меня сегодня?")
    assert live.api.sends(since=mark) == []

    # another type is another line, for him and for the owner
    gpt.llm.fail = KeyError("x")
    mark = live.api.mark()
    await say_as(live, UID, "что у меня послезавтра?")
    assert live.api.texts(chat=UID, since=mark) == [GUEST_ERROR]
    assert live.api.texts(chat=owner_chat, since=mark) == [error_text("KeyError")]

    # an hour later the first type is a line again
    live.clock.set(live.clock.now() + timedelta(hours=1))
    gpt.llm.fail = RuntimeError("купить молоко")
    mark = live.api.mark()
    await say_as(live, UID, "что у меня в пятницу?")
    assert live.api.texts(chat=UID, since=mark) == [GUEST_ERROR]
    assert live.api.texts(chat=owner_chat, since=mark) == [error_text("RuntimeError")]


async def test_the_error_line_is_per_person_and_the_owners_own_failure_has_no_second_one(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await admit(live, UID)
    await admit(live, SIS)
    owner_chat = live.ctx.owner.chat_id
    for uid in (UID, SIS):
        live.guest_gpt[uid].llm.fail = RuntimeError("купить молоко")

    # keyed by (person, type): both are told once; the owner's line stays keyed by type only: one for the two
    mark = live.api.mark()
    await say_as(live, UID, "что у меня завтра?")
    await say_as(live, SIS, "что у меня завтра?")
    await say_as(live, UID, "что у меня сегодня?")
    assert live.api.texts(chat=UID, since=mark) == [GUEST_ERROR]
    assert live.api.texts(chat=SIS, since=mark) == [GUEST_ERROR]
    assert live.api.texts(chat=owner_chat, since=mark) == [error_text("RuntimeError")]

    # the owner's failure an hour later: his line, and nothing to either of them
    live.clock.set(live.clock.now() + timedelta(hours=1))
    live.gpt.llm.fail = RuntimeError("купить хлеб")
    mark = live.api.mark()
    await live.say("что у меня завтра?")
    assert live.api.texts(since=mark) == [error_text("RuntimeError")]
    assert live.api.texts(chat=UID, since=mark) == [] and live.api.texts(chat=SIS, since=mark) == []


class Broken(Feature):
    name = "broken"

    def gate_router(self) -> Router:
        router = Router(name="broken-gate")
        router.message.filter(F.chat.id == GROUP)

        @router.message()
        async def boom(message: Message) -> None:
            raise ValueError("a groupmate's text")

        return router


async def test_a_failure_in_the_groupmates_chat_tells_the_owner_not_the_guest_nor_the_chat(make_live, tmp_path):
    live = await guest_live(await make_live(features=[Broken(), *load_features()], group_chat_id=GROUP), tmp_path)
    await admit(live, UID)  # a guest who is a groupmate too
    mark = live.api.mark()
    await live.say("сдал лабу", chat=Chat(id=GROUP, type="supergroup", title="группа"), thread=None, user=UID)
    assert live.api.texts(chat=live.ctx.owner.chat_id, since=mark) == [error_text("ValueError")]
    assert live.api.texts(chat=UID, since=mark) == [] and live.api.texts(chat=GROUP, since=mark) == []


def _commands_of(routers) -> set[str]:
    """Every command name the routers register (their Command filters), the Russian aliases too."""
    names: set[str] = set()
    for router in routers:
        for sub in router.chain_tail:
            for handler in sub.message.handlers:
                for flt in handler.filters:
                    names |= {c for c in getattr(flt.callback, "commands", ()) if isinstance(c, str)}
    return names


async def test_guest_unknown_command(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features(), group_chat_id=GROUP), tmp_path)
    await admit(live, UID)
    gpt = live.guest_gpt[UID]

    # a command nobody handles for him (the owner's features are not his, nor a made-up one): one line, no model
    for n, text in enumerate(["/foo", "/foo bar baz", "/mail"], start=100):  # /board and /sport are his now
        mark = live.api.mark()
        sent = await say_as(live, UID, text, msg_id=n)
        (line,) = live.api.sends(chat=UID, since=mark)
        assert line.text == UNKNOWN_COMMAND, text
        assert line.reply_parameters is not None and line.reply_parameters.message_id == sent.message_id
    assert gpt.asked() == [] and live.gpt.asked() == []

    # not a command at all (a path, a lone slash): silent as before
    mark = live.api.mark()
    for text in ["/usr/bin/env", "/", "/ 5 минут"]:
        await say_as(live, UID, text)
    assert live.api.sends(chat=UID, since=mark) == []

    # every command a router answers him with is answered by it, never by the last resort
    mine = {r.name: r for r in live.dp.sub_routers}
    handled = _commands_of([mine[n] for n in ("core-commands", "access", "proactive", "study", *installed("markets"))])
    assert {"day", "week", "settings", "study", "pairs", "dd", "hide", "unhide", "export", "forget", "help", "start",
            "undo", "what", "memory", "today", "status", "q"} <= handled
    mark = live.api.mark()
    for name in sorted(handled):
        await say_as(live, UID, f"/{name}")
    assert UNKNOWN_COMMAND not in live.api.texts(chat=UID, since=mark)
    assert len(live.api.sends(chat=UID, since=mark)) >= len(handled) - 2  # each answered by its own handler


async def test_the_unknown_command_line_is_the_owners_only_in_his_chats_with_the_bot(make_live, tmp_path):
    """His unknown command in «бот», his private chat and itmo gets the line (from
    itmo — in «бот»); never in a topic the bot does not read, nor in the groupmates' chat."""
    live = await guest_live(await make_live(features=load_features(), group_chat_id=GROUP), tmp_path)
    await admit(live, UID)
    groupmates = Chat(id=GROUP, type="supergroup", title="группа")
    mark = live.api.mark()
    await live.say("/foo")  # the owner in «бот»
    await live.say("/foo", chat=private(OWNER), thread=None)  # his private chat
    await live.say("/foo", thread=ITMO)  # answered in «бот»; summary he only reads
    assert live.api.texts(since=mark) == [UNKNOWN_COMMAND] * 3
    mark = live.api.mark()
    await live.say("/foo", thread=60)  # a topic the bot does not read (work)
    await live.say("/foo", chat=groupmates, thread=None, user=501)  # a groupmate in their chat
    await live.say("/foo", chat=groupmates, thread=None, user=UID)  # the guest himself, there
    await live.say("/foo", chat=groupmates, thread=None, user=OWNER)
    assert UNKNOWN_COMMAND not in live.api.texts(since=mark)

    # a stranger's private chat is the access service's (its own hint), not the guest's last resort
    await live.say("/foo", chat=private(SIS), thread=None, user=SIS)
    assert UNKNOWN_COMMAND not in live.api.texts(since=mark)


async def test_the_last_resort_sits_in_the_last_router_of_the_dispatcher(make_live):
    live = await make_live(features=load_features())
    assert live.dp.sub_routers[-1].name == "core-messages"  # a router added after it would be shadowed by it


def _media(n: int, *, caption: str | None = None, **content) -> Message:
    return Message(message_id=n, date=WHEN, chat=private(UID), from_user=User(id=UID, is_bot=False, first_name="Б"),
                   caption=caption, **content)


def _contents() -> dict[str, dict]:
    ids = {"file_id": "f", "file_unique_id": "u"}
    return {
        "voice": {"voice": Voice(**ids, duration=3)},
        "video note": {"video_note": VideoNote(**ids, length=240, duration=3)},
        "audio": {"audio": Audio(**ids, duration=30)},
        "video": {"video": Video(**ids, width=640, height=480, duration=5)},
        "photo": {"photo": [PhotoSize(**ids, width=1, height=1)]},
        "document": {"document": Document(**ids, file_name="hw2.zip")},
    }


async def test_guest_media_no_llm_calls(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await admit(live, UID)
    gpt = live.guest_gpt[UID]
    owner_calls, his_calls = len(live.llm.calls), len(gpt.llm.calls)

    # no caption: the one honest line to his chat and not a single model call, his or the owner's (his photos are read:
    # tests/test_guest_media.py)
    for n, (kind, content) in enumerate(((k, c) for k, c in _contents().items() if k != "photo"), start=200):
        mark = live.api.mark()
        sent = _media(n, **content)
        await live.feed("message", sent)
        (line,) = live.api.sends(since=mark)
        assert line.chat_id == UID and line.text == NO_MEDIA, kind
        assert line.reply_parameters is not None and line.reply_parameters.message_id == n
    assert len(gpt.llm.calls) == his_calls and len(live.llm.calls) == owner_calls

    # a sticker: no reply at all
    mark = live.api.mark()
    sticker = Sticker(file_id="s", file_unique_id="s", type="regular", width=512, height=512, is_animated=False,
                      is_video=False)
    await live.feed("message", _media(300, sticker=sticker))
    assert live.api.sends(since=mark) == [] and len(gpt.llm.calls) == his_calls

    # a caption is a message like typed text: exactly the model calls typing it costs, none of them the owner's
    mark, before = live.api.mark(), len(gpt.llm.calls)
    await live.feed("message", _media(301, caption="купить хлеб", video=_contents()["video"]["video"]))
    captioned = gpt.asked()[before:]
    assert captioned == ["assistant"] and NO_MEDIA not in live.api.texts(chat=UID, since=mark)
    mark, before = live.api.mark(), len(gpt.llm.calls)
    await say_as(live, UID, "купить хлеб")
    assert gpt.asked()[before:] == captioned
    assert len(live.llm.calls) == owner_calls


# --- «не работает» is not /bug; the tickets themselves: tests/test_tickets.py ---

async def test_broken_phrase_is_not_a_bug(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    live.guest_gpt[UID].on("assistant", news("сломалось колесо", topic="private"))
    mark = live.api.mark()
    for n, text in enumerate(["сломалось колесо", "не работает утро"], start=410):
        await say_as(live, UID, text, msg_id=n)
    # recorded as an item like any other message; the owner hears nothing
    assert "сломалось колесо" in [i.title for i in await guest.items.open_items()]
    assert live.api.texts(chat=OWNER, since=mark) == []
    assert not [t for t in live.api.texts(since=mark) if "🐞" in t]


# --- a revoked person's own exit: /export and /forget while his folder is kept -------------------------------------

async def revoke(live: Live, uid: int) -> None:
    """The owner's «Отозвать» in /users: his context closes, his folder stays 30 days."""
    await live.press(f"acc:rv:{uid}", under=1, chat=private(OWNER), thread=None, user=OWNER)
    assert live.ctx.tenants.get(uid) is None and live.ctx.access.users[uid].revoked_at is not None


async def test_revoked_can_export(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    guest = await admit(live, UID)
    await guest.items.insert(Item(type=ItemType.TASK, title="купить хлеб", topic="private", status=ItemStatus.ACTIVE))
    await revoke(live, UID)

    # his archive from the folder, without a context of his own (he is not in the registry, no model is asked)
    mark = live.api.mark()
    await say_as(live, UID, "/export")
    (doc,) = live.api.named("SendDocument", since=mark)
    assert doc.chat_id == UID and doc.document.filename == "planner-export.zip"
    with zipfile.ZipFile(io.BytesIO(doc.document.data)) as archive:
        assert "planner.db" in archive.namelist() and "купить хлеб" in archive.read("plan.md").decode()
    assert live.ctx.tenants.get(UID) is None and live.guest_gpt[UID].asked() == []


async def test_revoked_can_forget(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await admit(live, UID)
    folder = user_dir(tmp_path, UID)
    await revoke(live, UID)

    # /forget asks once more; «Нет» changes nothing
    mark = live.api.mark()
    await say_as(live, UID, "/forget")
    (ask,) = live.api.sends(chat=UID, since=mark)
    assert ask.text == acc.FORGET_ASK and buttons(ask) == ["acc:fg", "acc:fgno"]
    await live.press("acc:fgno", under=1, chat=private(UID), thread=None, user=UID)
    assert folder.exists()

    # «Да»: the folder goes at once (the wipe the owner's «Отозвать и стереть» uses), the ban stays a ban
    await live.press("acc:fg", under=1, chat=private(UID), thread=None, user=UID)
    assert not folder.exists() and live.api.texts(chat=UID)[-1] == acc.FORGOTTEN_REVOKED
    row = live.ctx.access.users[UID]
    assert row.status == "blocked" and row.revoked_at is None and row.consent_at is None
    assert live.ctx.tenants.get(UID) is None and live.guest_gpt[UID].asked() == []


async def test_revoked_other_text_unchanged(make_live, tmp_path):
    live = await guest_live(await make_live(features=load_features()), tmp_path)
    await admit(live, UID)
    await revoke(live, UID)

    # anything but those two stays silence, as before: no answer, no model call, no context
    mark, asked = live.api.mark(), len(live.guest_gpt[UID].asked())
    for n, text in enumerate(["привет", "купить молоко", "/start", "/help", "/day", "/bug утро не пришло"], start=500):
        await say_as(live, UID, text, msg_id=n)
    await live.press("cap:1:undo", under=1, chat=private(UID), thread=None, user=UID)
    await live.press("acc:yes", under=1, chat=private(UID), thread=None, user=UID)  # no consent to give any more
    assert live.api.sends(since=mark) == [] and live.api.edits(since=mark) == []
    assert len(live.guest_gpt[UID].asked()) == asked and live.ctx.tenants.get(UID) is None

    # a folder already purged (the daily job, 30 days on) and a ban of the owner's (never a member): not even those two
    await live.say("/start", chat=private(SIS), thread=None, user=SIS, name="Сестра")
    await live.press(f"acc:ban:{SIS}", under=1, chat=private(OWNER), thread=None, user=OWNER)
    assert live.ctx.access.users[SIS].status == "blocked" and live.ctx.access.users[SIS].revoked_at is None
    live.clock.set(live.clock.now() + timedelta(days=acc.KEEP_DAYS + 1))
    await live.ctx.access.daily()
    assert not user_dir(tmp_path, UID).exists() and live.ctx.access.users[UID].revoked_at is None
    mark = live.api.mark()
    for uid in (UID, SIS):
        for text in ("/export", "/forget"):
            await say_as(live, uid, text)
    assert live.api.sends(chat=UID, since=mark) == [] and live.api.sends(chat=SIS, since=mark) == []
    assert live.api.named("SendDocument", since=mark) == []


async def test_a_long_week_fits_one_message(make_live, tmp_path):
    """A busy /week (or /day) is cut at whole lines below Telegram's 4096 characters, with a line that says so — not a
    message Telegram refuses, which he would see as «Что-то сломалось»."""
    from planner.services.days import MORE

    live = await guest_live(await make_live(), tmp_path)
    guest = await admit(live, UID)
    start = live.clock.now().replace(hour=9, minute=0) + timedelta(days=1)
    for n in range(60):
        await guest.items.insert(Item(type=ItemType.TASK, title=f"дело номер {n} " + "с длинным названием " * 4,
                                      topic="summary", status=ItemStatus.ACTIVE,
                                      start_at=start + timedelta(minutes=n), end_at=None))
    for command in ("/week", "/day"):
        mark = live.api.mark()
        await say_as(live, UID, command)
        (text,) = live.api.texts(chat=UID, since=mark)
        assert len(text) <= 4096 and text.endswith(MORE) and "дело номер 0 " in text, command



async def test_routines_are_his_own(make_live, tmp_path):
    """/routines left MAIN_ONLY: a guest lists his own routines, never the owner's."""
    live = await guest_live(await make_live(features=load_features(), group_chat_id=GROUP), tmp_path)
    await admit(live, UID)
    await live.ctx.items.insert(Item(type=ItemType.TASK, title="ПОЛИВ-ВЛАДЕЛЬЦА", topic="summary",
                                     status=ItemStatus.ACTIVE, meta={"rrule": "FREQ=WEEKLY;BYDAY=SA"}))
    mark = live.api.mark()
    await say_as(live, UID, "/routines", msg_id=500)
    (line,) = live.api.sends(chat=UID, since=mark)
    assert "ПОЛИВ-ВЛАДЕЛЬЦА" not in line.text and line.text != UNKNOWN_COMMAND and "только у владельца" not in line.text
