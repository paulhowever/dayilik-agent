"""Albums: parts sharing a media_group_id are collected for a moment and handled as one message."""

from datetime import datetime, timezone

import pytest
from aiogram import Dispatcher
from aiogram.types import Chat, Message, PhotoSize, Update, User

from planner.bot.middleware import AccessMiddleware
from planner.features.media import CHAT_HINT, MediaFeature
from planner.features.media.albums import AlbumBuffer
from planner.features.media.files import FileRef
from tests.fakes import CHAT, OWNER, make_env, make_msg, test_bot

JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 32
FORUM = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")


def _answer(items=()):
    return lambda content: {"doc_type": "скриншоты", "summary": "Два экрана", "items": list(items),
                            "closes_item_id": None}


def _item(title, source):
    return {"type": "deadline", "title": title, "date": "2026-10-23", "start_time": None, "end_date": None,
            "end_time": None, "topic_guess": "itmo", "subject": None, "stage": None, "confidence": 0.9,
            "source": source}


def _photos(first_id, count, **kw):
    return [(make_msg("", msg_id=first_id + n, kind="photo", **kw), FileRef("p", "photo", 1_000, "image/jpeg"))
            for n in range(count)]


async def test_buffer_flushes_all_parts_once_in_arrival_order():
    buf = AlbumBuffer(wait=0.01)
    got = []

    async def flush(parts):
        got.append(parts)

    buf.add(("c", "g1"), "a", flush)
    buf.add(("c", "g1"), "b", flush)
    buf.add(("c", "g2"), "x", flush)
    await buf.drain()
    assert sorted(got) == [["a", "b"], ["x"]]


async def test_buffer_survives_a_failing_flush():
    buf = AlbumBuffer(wait=0.0)

    async def flush(parts):
        raise RuntimeError("boom")

    buf.add("k", 1, flush)
    await buf.drain()  # logged, not raised


async def test_album_is_one_model_call_one_caption_one_set_of_items(db, clock):
    feature = MediaFeature()
    env = await make_env(db, clock, features=[feature])
    env.llm.responses["media_file"] = _answer([_item("сдать отчёт", "сдать отчёт до 23 октября")])
    env.tg.files["p"] = JPEG_BYTES
    one = make_msg("", msg_id=40, kind="photo", thread_id=20, topic="itmo")
    two = make_msg("сдать до пятницы", msg_id=41, kind="photo", thread_id=20, topic="itmo")
    file = FileRef("p", "photo", 1_000, "image/jpeg")
    await feature.handle_album(env.ctx, [(two, file), (one, file)])

    assert len(env.llm.calls) == 1
    content = env.llm.calls[0][2]
    assert [b["type"] for b in content] == ["image", "image", "text"]
    assert "сдать до пятницы" in content[2]["text"] and "Файлов: 2" in content[2]["text"]
    assert len(await env.ctx.items.by_source(CHAT, 40)) == 1
    assert env.tg.reactions == [(40, "👌")]
    assert (await env.ctx.messages.get(CHAT, 41))["kind"] == "photo"  # the other part is stored too


async def test_album_without_items_gets_one_answer(db, clock):
    feature = MediaFeature()
    env = await make_env(db, clock, features=[feature])
    env.llm.responses["media_file"] = _answer()
    env.tg.files["p"] = JPEG_BYTES
    await feature.handle_album(env.ctx, _photos(50, 3))
    assert len(env.llm.calls) == 1 and len(env.tg.sent) == 1 and "Дел не нашёл" in env.tg.sent[0].text


async def test_album_takes_three_files_and_says_about_the_rest(db, clock):
    feature = MediaFeature()
    env = await make_env(db, clock, features=[feature])
    env.llm.responses["media_file"] = _answer()
    env.tg.files["p"] = JPEG_BYTES
    await feature.handle_album(env.ctx, _photos(60, 5))
    assert sum(b["type"] == "image" for b in env.llm.calls[0][2]) == 3
    assert "не взял файлов: 2" in env.tg.sent[-1].text


async def test_album_in_the_chat_with_the_bot_gets_one_hint(db, clock):
    """Capture off in «бот»: the old hint, once for the album. The file is in the fake: without it the one
    message would be «Не смог скачать файл», not the hint."""
    feature = MediaFeature()
    env = await make_env(db, clock, features=[feature])
    await env.ctx.kv.set("asks_capture", False)
    env.tg.files["p"] = JPEG_BYTES  # downloadable: nothing but the switch keeps the files out of the plan
    await feature.handle_album(env.ctx, _photos(70, 2, topic="bot"))
    (hint,) = env.tg.sent
    assert hint.text == CHAT_HINT and "в план не попадают" in hint.text and hint.reply_to == 70
    assert env.llm.calls == [] and await env.ctx.items.by_source(CHAT, 70) == []


@pytest.mark.nonprod(plan_source="pin")
async def test_album_of_other_files_is_handled_part_by_part(db, clock):
    feature = MediaFeature()
    env = await make_env(db, clock, features=[feature])
    zip_file = FileRef("z", "document", 100, "application/zip", "a.zip")
    parts = [(make_msg("лаба 5", msg_id=80, kind="doc"), zip_file), (make_msg("", msg_id=81, kind="doc"), zip_file)]
    await feature.handle_album(env.ctx, parts)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 80)] == ["лаба 5"]  # caption fallback as before


@pytest.fixture
async def wired(db, clock):
    feature = MediaFeature(album_wait=0.02)
    env = await make_env(db, clock, features=[feature])
    env.feature = feature
    dp = Dispatcher()
    dp["ctx"] = env.ctx
    dp.update.outer_middleware(AccessMiddleware(env.ctx.settings))
    dp.include_routers(feature.router())
    bot = test_bot()
    env.feed = lambda n, **kw: dp.feed_update(bot, Update(update_id=n, **kw))
    yield env
    await bot.session.close()


def _photo(message_id, file_id, caption=None, group="g1"):
    return Message(
        message_id=message_id, date=datetime(2026, 10, 16, 8, 0, tzinfo=timezone.utc), chat=FORUM,
        from_user=User(id=OWNER, is_bot=False, first_name="P"), message_thread_id=20, is_topic_message=True,
        caption=caption, media_group_id=group,
        photo=[PhotoSize(file_id=file_id, file_unique_id=file_id, width=800, height=600, file_size=2_000)])


async def test_album_through_the_dispatcher_is_one_call(wired):
    env = wired
    env.llm.responses["media_file"] = _answer([_item("сдать отчёт", "сдать отчёт до 23 октября")])
    env.tg.files["a"] = env.tg.files["b"] = JPEG_BYTES
    await env.feed(1, message=_photo(90, "a"))
    await env.feed(2, message=_photo(91, "b", caption="сдать отчёт"))
    assert env.llm.calls == []  # still collecting
    await env.feature.albums(env.ctx).drain()
    assert len(env.llm.calls) == 1 and sum(b["type"] == "image" for b in env.llm.calls[0][2]) == 2
    assert len(env.tg.reactions) == 1
