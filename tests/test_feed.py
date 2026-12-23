"""The bot's feed (role feed, «лента»): summaries go there when the role is bound, the dialog stays in «бот»;
photos and PDFs sent to «бот» are recorded with a receipt."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from aiogram.methods import SendMessage
from aiogram.types import Chat, Message, User

from planner.features.media import CHAT_HINT, MediaFeature
from planner.features.media.files import FileRef
from planner.features import load_features
from planner.features.proactive import ProactiveFeature
from planner.features.proactive.morning import run_morning
from planner.models import Item, ItemStatus, ItemType
from planner.topics import CHAT_ROLES, KNOWN_ROLES, topic_role
from tests.fakes import BOT_THREAD, CHAT, OWNER, live_env, make_env, make_msg, feed

MSK = ZoneInfo("Europe/Moscow")
FORUM = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")
FEED = 100
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 32
PDF = b"%PDF-1.4\n1 0 obj << >> endobj\ntrailer\n%%EOF"
NONE = {"text": "", "action": "none", "action_arg": "", "tool": "none", "tool_query": "", "tool_topic": "",
        "tool_from": "", "tool_to": "", "capture": "no", "capture_topic": "", "capture_lines": ""}


@pytest.fixture
async def live(db, clock):
    e = await live_env(db, clock, features=[*load_features(("praise",)), ProactiveFeature()])
    e.n = 0
    yield e
    await e.bot.session.close()


def _msg(msg_id, text, *, thread, reply_to=None, entities=None, edited=False):
    extra = {"edit_date": int(datetime(2026, 10, 16, 9, 30, tzinfo=UTC).timestamp())} if edited else {}
    if reply_to is not None:
        extra["reply_to_message"] = Message(message_id=reply_to, date=datetime(2026, 10, 16, 8, 0, tzinfo=UTC),
                                            chat=FORUM, from_user=User(id=1, is_bot=True, first_name="bot"),
                                            text="Время?")
    return Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=FORUM,
                   from_user=User(id=OWNER, is_bot=False, first_name="P"), text=text, message_thread_id=thread,
                   is_topic_message=True, entities=entities, **extra)


def threads(env, start=0):
    return [m.message_thread_id for m in env.session.sends()[start:]]


# --- the role ---------------------------------------------------------------------------------------------

def test_feed_is_a_known_role_with_its_aliases_and_a_chat():
    assert "feed" in KNOWN_ROLES and "feed" in CHAT_ROLES
    assert topic_role("лента") == "feed" and topic_role("Сводки") == "feed" and topic_role("feed") == "feed"


# --- where things go --------------------------------------------------------------------------------------


@pytest.mark.nonprod(feed=False)
async def test_without_a_feed_everything_goes_to_bot_as_before(live):
    live.clock.set(datetime(2026, 10, 16, 8, 30, tzinfo=MSK))
    live.llm.rules = {"справку": {"type": "task", "date": "2026-10-16"}}
    await live.ctx.intake.handle_message(make_msg("занести справку сегодня", msg_id=500))
    assert await run_morning(live.ctx) is not None
    assert set(threads(live)) == {BOT_THREAD}


async def test_the_notifier_and_the_quiet_redirect_resolve_the_feed(db, clock):
    env = await make_env(db, clock)
    await env.ctx.topics.upsert(BOT_THREAD, "бот")
    assert await env.ctx.topics.feed_thread() == BOT_THREAD
    await env.ctx.notifier.send("ai_radar", "радар", topic="feed")
    await env.ctx.topics.upsert(FEED, "лента")
    assert await env.ctx.topics.feed_thread() == FEED
    await env.ctx.notifier.send("ai_radar", "радар", topic="feed")
    assert [s.thread_id for s in env.tg.sent] == [BOT_THREAD, FEED]


async def test_a_reply_in_the_feed_to_a_prompt_is_handled_like_in_bot(live):
    await live.ctx.topics.upsert(FEED, "лента")
    item = await live.ctx.items.insert(Item(type=ItemType.TASK, title="созвон", status=ItemStatus.ACTIVE,
                                            start_at=datetime(2026, 10, 17, tzinfo=MSK), all_day=True))
    await live.ctx.pending.add(CHAT, 900, "time", item.id)
    live.session.responses["EditMessageText"] = True  # «🕒 время обновлено» on the prompt
    await feed(live, _msg(601, "14:30", thread=FEED, reply_to=900))
    changed = await live.ctx.items.get(item.id)
    assert not changed.all_day and live.ctx.clock.local(changed.start_at).hour == 14
    assert [c for c in live.llm.calls if c[0] == "assistant"] == []


async def test_text_written_in_the_feed_is_answered_like_in_bot(live):
    await live.ctx.topics.upsert(FEED, "лента")
    live.llm.responses["assistant"] = lambda content: {**NONE, "text": "ок"}
    await feed(live, _msg(602, "а что на завтра?", thread=FEED))
    (sent,) = live.session.sends()
    assert isinstance(sent, SendMessage) and sent.message_thread_id == FEED and sent.text == "ок"
    assert await live.ctx.items.by_source(CHAT, 602) == []


# --- photos and PDFs in «бот» -----------------------------------------------------------------------------

async def _media(db, clock, tmp_path):
    feature = MediaFeature()
    env = await make_env(db, clock, features=[feature], data_dir=str(tmp_path))
    await env.ctx.topics.upsert(BOT_THREAD, "бот")
    env.ctx.discover[:] = [d for d in env.ctx.discover if not d.repeat]  # no next-step buttons (test_next_step_receipt)
    env.feature = feature
    env.tg.files["ph"] = JPEG
    env.tg.files["pdf"] = PDF
    return env


def _answer(*items, doc_type="скан задания", summary="ДЗ по вычгему"):
    return lambda content: {"doc_type": doc_type, "summary": summary, "items": list(items), "closes_item_id": None}


def _item(title, *, date=None, topic_guess="", type_="deadline"):
    return {"type": type_, "title": title, "date": date, "start_time": None, "end_date": None, "end_time": None,
            "topic_guess": topic_guess, "subject": None, "stage": None, "confidence": 0.9, "source": title}


async def test_a_photo_in_bot_is_recorded_with_the_topic_from_the_caption(db, clock, tmp_path):
    env = await _media(db, clock, tmp_path)
    env.llm.responses["media_file"] = _answer(_item("дз вычгем", date="2026-11-24", topic_guess="gym"))
    await env.feature.handle(env.ctx, make_msg("скан в итмо", msg_id=700, thread_id=BOT_THREAD, topic="bot",
                                               kind="photo"), FileRef("ph", "photo", 1_000))
    (item,) = await env.ctx.items.by_source(CHAT, 700)
    assert item.topic == "itmo" and item.status == ItemStatus.ACTIVE  # the caption outranks the model's guess
    receipt = env.tg.sent[-1]
    assert receipt.thread_id == BOT_THREAD and receipt.reply_to == 700
    assert receipt.text == "📄 скан задания: ДЗ по вычгему\n📌 дз вычгем · до вт 24.11 · itmo"
    assert receipt.buttons() == ["cap:1:undo"] and all(s.thread_id not in (10, 20) for s in env.tg.sent)

    from planner.services import capture

    assert await capture.press(env.ctx, 1, "undo", chat_id=CHAT, msg_id=receipt.msg_id, html="") == "Убрал"
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.DROPPED


async def test_a_pdf_in_bot_without_a_topic_in_the_caption_takes_the_models(db, clock, tmp_path):
    env = await _media(db, clock, tmp_path)
    env.llm.responses["media_file"] = _answer(_item("зал: новая программа", topic_guess="gym", type_="task"))
    await env.feature.handle(env.ctx, make_msg("", msg_id=701, thread_id=BOT_THREAD, topic="bot", kind="doc"),
                             FileRef("pdf", "document", 1_000, "application/pdf", "plan.pdf"))
    (item,) = await env.ctx.items.by_source(CHAT, 701)
    assert item.topic == "gym" and env.tg.sent[-1].text.endswith("📌 зал: новая программа · gym")


async def test_an_album_in_bot_gets_one_receipt(db, clock, tmp_path):
    env = await _media(db, clock, tmp_path)
    env.llm.responses["media_file"] = _answer(_item("лаба 3", type_="task"), _item("лаба 4", type_="task"))
    parts = [(make_msg("лабы", msg_id=n, thread_id=BOT_THREAD, topic="bot", kind="photo"), FileRef("ph", "photo", 900))
             for n in (702, 703)]
    await env.feature.handle_album(env.ctx, parts)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 702)] == ["лаба 3", "лаба 4"]
    (receipt,) = [s for s in env.tg.sent if s.buttons()]
    assert receipt.text.count("📌") == 2 and len([c for c in env.llm.calls if c[0] == "media_file"]) == 1


async def test_a_file_matching_an_open_item_does_not_pull_it_onto_the_file(db, clock, tmp_path):
    env = await _media(db, clock, tmp_path)
    env.llm.rules = {"дз вычгем": {"type": "deadline", "title": "дз вычгем", "date": "2026-11-24"}}
    await env.ctx.intake.handle_message(make_msg("дз вычгем до 24.11", msg_id=704, thread_id=20, topic="itmo"))
    env.llm.responses["media_file"] = _answer(_item("дз вычгем", date="2026-11-24"))
    await env.feature.handle(env.ctx, make_msg("", msg_id=705, thread_id=BOT_THREAD, topic="bot", kind="photo"),
                             FileRef("ph", "photo", 1_000))
    (item,) = [i for i in await env.ctx.items.query(statuses=[ItemStatus.ACTIVE]) if i.title == "дз вычгем"]
    assert item.source_msg_id == 704 and "уже в плане" in env.tg.sent[-1].text


async def test_files_in_bot_with_capture_off_still_get_the_hint(db, clock, tmp_path):
    env = await _media(db, clock, tmp_path)
    await env.ctx.kv.set("asks_capture", False)
    await env.feature.handle(env.ctx, make_msg("", msg_id=706, thread_id=BOT_THREAD, topic="bot", kind="photo"),
                             FileRef("ph", "photo", 1_000))
    assert env.tg.sent[-1].text == CHAT_HINT and env.llm.calls == []


async def test_a_spreadsheet_in_bot_is_not_read_into_the_plan(db, clock, tmp_path):
    env = await _media(db, clock, tmp_path)
    await env.feature.handle(env.ctx, make_msg("", msg_id=707, thread_id=BOT_THREAD, topic="bot", kind="doc"),
                             FileRef("x", "document", 1_000, "application/vnd.ms-excel.sheet.macroenabled.12",
                                     "t.xlsm"))
    assert "фото и PDF" in env.tg.sent[-1].text and env.llm.calls == []


async def test_the_caption_of_an_unread_file_in_bot_is_news(db, clock, tmp_path):
    """A zip forwarded with «дз 2 до 8.11»: its caption is a message, not answered with the hint only."""
    env = await _media(db, clock, tmp_path)
    env.llm.rules = {"дз 2": {"type": "deadline", "title": "дз 2", "date": "2026-11-08"}}
    env.llm.responses["assistant"] = lambda content: {
        "text": "", "action": "none", "action_arg": "", "tool": "none", "tool_query": "", "tool_topic": "",
        "tool_from": "", "tool_to": "", "capture": "yes", "capture_topic": "itmo", "capture_lines": "дз 2 до 8.11"}
    await env.feature.handle(env.ctx, make_msg("дз 2, срок до 8.11", msg_id=708, thread_id=BOT_THREAD, topic="bot",
                                               kind="doc"),
                             FileRef("z", "document", 1_000, "application/zip", "hw2_students.zip"))
    (item,) = await env.ctx.items.by_source(CHAT, 708)
    assert item.topic == "itmo" and "📌 дз 2" in env.tg.sent[-1].text
    assert not any("фото и PDF" in s.text for s in env.tg.sent)


async def test_the_bot_thread_follows_bot_topic_and_a_refused_value_falls_back_to_bot(db, clock):
    env = await make_env(db, clock)
    await env.ctx.topics.upsert(BOT_THREAD, "бот")
    await env.ctx.topics.upsert(70, "asks", role="asks")
    await env.ctx.topics.upsert(30, "docs", role="docs")
    assert await env.ctx.bot_thread() == BOT_THREAD
    await env.ctx.kv.set("bot_topic", "asks")
    assert await env.ctx.bot_thread() == await env.ctx.feed_thread() == 70
    await env.ctx.db.execute("UPDATE settings SET value = ? WHERE key = 'bot_topic'", ('"docs"',))
    assert await env.ctx.bot_thread() == await env.ctx.feed_thread() == BOT_THREAD


@pytest.mark.parametrize("value", ["gym", "fam", "it", "work", "me", "general"])
def test_bot_topic_refuses_a_topic_the_bot_does_not_read(value):
    """The dialog there would be thrown away unread."""
    from planner.repo.topics import chat_role
    from planner.settings import validate_setting

    with pytest.raises(ValueError):
        validate_setting("bot_topic", value)
    assert chat_role(value) == "bot"  # a value saved before the rule
