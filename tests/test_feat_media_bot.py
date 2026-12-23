"""Media feature through the aiogram dispatcher: filters, conversion, forwards, the docs topic left alone."""

from datetime import datetime, timezone

import pytest
from aiogram import Dispatcher, F, Router
from aiogram.types import (
    Chat,
    Document,
    Message,
    MessageOriginChannel,
    MessageOriginUser,
    PhotoSize,
    Update,
    User,
    Voice,
)

from planner.bot.middleware import AccessMiddleware
from planner.features.media import MediaFeature
from planner.features.media.files import MB, file_of
from tests import fakes
from tests.fakes import CHAT, OWNER, make_env, test_bot
from tests.test_capture import BOT, news

FORUM = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 32


class FakeTranscriber:
    def __init__(self, text: str) -> None:
        self.text = text

    async def transcribe(self, data: bytes, *, kind: str) -> str:
        return self.text


def _message(thread_id: int | None = None, **kw) -> Message:
    base = dict(
        message_id=5, date=datetime(2026, 10, 16, 8, 0, tzinfo=timezone.utc), chat=FORUM,
        from_user=User(id=OWNER, is_bot=False, first_name="P"),
    )
    if thread_id is not None:
        base.update(message_thread_id=thread_id, is_topic_message=True)
    base.update(kw)
    return Message(**base)


@pytest.fixture
async def wired(db, clock):
    feature = MediaFeature(transcriber=FakeTranscriber("купить кроссовки"))
    env = await make_env(db, clock, features=[feature])
    later = Router(name="later-feature")
    env.later_docs = []

    @later.message(F.document)
    async def later_doc(message: Message) -> None:  # stands in for a feature included after media
        env.later_docs.append(message.message_id)

    dp = Dispatcher()
    dp["ctx"] = env.ctx
    dp.update.outer_middleware(AccessMiddleware(env.ctx.settings))
    # Core routers are module singletons already attached elsewhere in the suite: only media + a later router.
    dp.include_routers(feature.router(), later)
    bot = test_bot()
    env.feed = lambda n, **kw: dp.feed_update(bot, Update(update_id=n, **kw))
    yield env
    await bot.session.close()


@pytest.fixture
async def production(db, clock, tmp_path):
    """The media feature behind the production dispatcher (build_dispatcher): the owner's way in is the
    «бот» topic; the bot does not read the topics a voice would be filed into."""
    feature = MediaFeature(transcriber=FakeTranscriber("купить кроссовки"))
    env = await make_env(db, clock, features=[feature], data_dir=str(tmp_path))
    await env.ctx.topics.upsert(BOT, "бот")
    async with fakes.wired(env):
        yield env


async def test_forwarded_voice_through_dispatcher(production):
    """A voice forwarded from a user to «бот»: the transcript is news for gym, the item keeps who it came from."""
    env = production
    env.tg.files["v1"] = b"ogg"
    env.llm.responses["assistant"] = news(topic="gym", lines="купить кроссовки")
    origin = MessageOriginUser(type="user", date=datetime(2026, 10, 15, tzinfo=timezone.utc),
                               sender_user=User(id=77, is_bot=False, first_name="Аня", last_name="К"))
    voice = _message(BOT, message_id=30, voice=Voice(file_id="v1", file_unique_id="u1", duration=12, file_size=900),
                     forward_origin=origin)
    await fakes.feed(env, voice)
    (item,) = await env.ctx.items.by_source(CHAT, 30)
    assert item.title == "купить кроссовки" and item.topic == "gym" and item.meta["forward_from"] == "Аня К"
    receipt = env.tg.sent[-1]
    assert receipt.thread_id == BOT and receipt.reply_to == 30
    stored = await env.ctx.messages.get(CHAT, 30)
    assert stored["kind"] == "voice" and stored["transcript"] == "купить кроссовки"


async def test_forwarded_photo_through_dispatcher(wired):
    env = wired
    env.tg.files["big"] = JPEG_BYTES
    env.llm.responses["media_file"] = lambda content: {
        "doc_type": "скриншот", "summary": "Анонс", "closes_item_id": None, "items": [{
            "type": "event", "title": "вебинар", "date": "2026-10-20", "start_time": "19:00", "end_date": None,
            "end_time": None, "topic_guess": "", "subject": None, "stage": None, "confidence": 0.9,
            "source": "вебинар во вторник в 19:00",
        }],
    }
    origin = MessageOriginChannel(type="channel", date=datetime(2026, 10, 1, tzinfo=timezone.utc),
                                  chat=Chat(id=-100555, type="channel", title="ИТМО"), message_id=1)
    photo = _message(20, message_id=31, caption="сходить", forward_origin=origin, photo=[
        PhotoSize(file_id="small", file_unique_id="s", width=90, height=90, file_size=1_000),
        PhotoSize(file_id="big", file_unique_id="b", width=1280, height=960, file_size=150_000),
    ])
    await env.feed(2, message=photo)
    (item,) = await env.ctx.items.by_source(CHAT, 31)
    assert item.title == "вебинар" and item.meta["forward_from"] == "ИТМО" and item.meta["via"] == "image"
    assert env.tg.reactions == [(31, "👌")]
    assert "Переслано от: ИТМО" in env.llm.calls[-1][2][1]["text"]


async def test_import_caption_is_left_to_later_features(wired):
    env = wired
    export = _message(80, message_id=32, caption="/import", document=Document(
        file_id="exp", file_unique_id="e", file_name="result.json", mime_type="application/json", file_size=10))
    await env.feed(3, message=export)
    assert env.later_docs == [32] and env.tg.sent == [] and env.llm.calls == []


async def test_docs_upload_and_caption_edit_leave_no_trace(wired):
    env = wired
    upload = _message(30, message_id=33, caption="#диплом", document=Document(
        file_id="d", file_unique_id="d", file_name="Диплом_скан.pdf", mime_type="application/pdf", file_size=10))
    await env.feed(4, message=upload)
    edited = _message(30, message_id=33, caption="#диплом #вуз", edit_date=1_760_600_000, document=upload.document)
    await env.feed(5, edited_message=edited)
    assert env.tg.sent == [] and env.llm.calls == []

    await env.feed(6, message=_message(10, message_id=34, text="/doc вуз"))  # the command is gone
    assert env.tg.sent == []


def test_file_of_picks_largest_photo_claude_accepts():
    msg = _message(photo=[
        PhotoSize(file_id="s", file_unique_id="1", width=90, height=90, file_size=1_000),
        PhotoSize(file_id="m", file_unique_id="2", width=1280, height=960, file_size=2 * MB),
        PhotoSize(file_id="xl", file_unique_id="3", width=4000, height=3000, file_size=6 * MB),
    ])
    ref = file_of(msg)
    assert (ref.file_id, ref.kind, ref.mime) == ("m", "photo", "image/jpeg")
    assert file_of(_message(text="просто текст")) is None
