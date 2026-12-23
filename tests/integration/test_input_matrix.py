"""Every kind of input in every place: recorded, or one honest line — never silence, never a lost caption (a zip's
caption must not vanish in «бот», nor for a guest).

The kinds are what Telegram delivers (text, photo, PDF, zip and docx with a caption, voice, video note, an album); the
places are the three the owner writes to («бот», itmo, his private chat; summary he only reads). The model is
scripted: the file's reader finds «дз 3» in the picture, the chat model takes the caption as news, whisper hears the
same words. In «бот» and the private chat
a photo or a PDF the bot cannot read, and any captioned file with capture off, keep the caption as a message."""

import pytest
from aiogram.types import Document, File, PhotoSize, Sticker, VideoNote, Voice

from planner.features.media import MediaFeature
from planner.llm.base import BudgetExceeded, LLMRefused, ProviderUnavailable
from tests.integration.harness import BOT_THREAD, FORUM, ITMO, OWNER, news, private

CAPTION = "дз 3 до 25.11"
MB = 1024 * 1024
PLACES = {
    "bot": {"chat": FORUM, "thread": BOT_THREAD},
    "itmo": {"chat": FORUM, "thread": ITMO},
    "dm": {"chat": private(OWNER), "thread": None},
}

FILES = {
    "photo": {"photo": [PhotoSize(file_id="p", file_unique_id="p", width=100, height=100, file_size=1000)]},
    "pdf": {"document": Document(file_id="d", file_unique_id="d", file_name="scan.pdf", mime_type="application/pdf",
                                 file_size=2000)},
    "zip": {"document": Document(file_id="z", file_unique_id="z", file_name="lab.zip", mime_type="application/zip",
                                 file_size=2000)},
    "docx": {"document": Document(
        file_id="x", file_unique_id="x", file_name="lab.docx", file_size=2000,
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    "voice": {"voice": Voice(file_id="v", file_unique_id="v", duration=5, mime_type="audio/ogg", file_size=100)},
    "video_note": {"video_note": VideoNote(file_id="n", file_unique_id="n", length=240, duration=5, file_size=100)},
    "sticker": {"sticker": Sticker(file_id="s", file_unique_id="s", type="regular", width=1, height=1,
                                   is_animated=False, is_video=False, emoji="👍")},
}
READ_BY_THE_MODEL = {  # what the file's reader makes of the picture: the deadline the caption names
    "doc_type": "задание", "summary": "дз", "closes_item_id": None,
    "items": [{"type": "deadline", "title": "дз 3", "date": "2026-11-25", "start_time": None, "end_date": None,
               "end_time": None, "topic_guess": "itmo", "subject": None, "stage": None, "confidence": 0.9,
               "source": CAPTION}],
}


class Heard:
    """whisper: every voice message says the caption's words."""

    async def transcribe(self, data, *, kind):
        return CAPTION


def raising(exc):
    def respond(content):
        raise exc

    return respond


@pytest.fixture
async def bench(make_live):
    """(live, send): a live bot with the media feature, and send(kind, place, size=…) that feeds one input."""
    feature = MediaFeature(transcriber=Heard(), album_wait=0.01)
    live = await make_live(features=[feature])
    live.api.session.responses["GetFile"] = File(file_id="f", file_unique_id="f", file_path="p")
    live.gpt.on("assistant", news(CAPTION))
    live.gpt.on("media_file", READ_BY_THE_MODEL)

    async def send(kind, place, *, caption=CAPTION, size=None):
        if kind == "text":
            await live.say(caption, **PLACES[place])
            return
        if kind == "album":  # two photos under one caption: the caption sits on the first part only
            for text in (caption, None):
                part = {"text": None, "caption": text, "media_group_id": "g1", **FILES["photo"]}
                await live.feed("message", live.message("", **PLACES[place]).model_copy(update=part))
            await feature.albums(live.ctx).drain()
            return
        update = {"text": None, "caption": caption or None, **FILES[kind]}
        if size is not None:  # a file over the 20 MB Telegram lets a bot download
            field = "photo" if kind == "photo" else "document"
            big = [p.model_copy(update={"file_size": size}) for p in FILES[kind][field]] if kind == "photo" else \
                FILES[kind][field].model_copy(update={"file_size": size})
            update[field] = big
        await live.feed("message", live.message("", **PLACES[place]).model_copy(update=update))

    return live, send


async def recorded(live) -> list[str]:
    return [i.title for i in await live.ctx.items.open_items() if "дз 3" in i.title]


def answered(live) -> bool:
    """A line to the owner or a reaction on his message: not silence."""
    return bool(live.api.sends() or live.api.reactions())


def kept(live, titles) -> bool:
    """The caption is not lost: a plan item came of it, or the chat model was asked with it like with typed text."""
    return bool(titles) or any(CAPTION in content for content in live.gpt.asked("assistant"))


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("kind", ["text", "photo", "pdf", "zip", "docx", "voice", "video_note", "album"])
@pytest.mark.nonprod(plan_source="pin")
async def test_every_kind_of_input_in_every_place_is_recorded_once_with_one_answer(bench, kind, place):
    live, send = bench
    await send(kind, place, caption=None if kind in ("voice", "video_note") else CAPTION)
    assert len(await recorded(live)) == 1  # recorded, and not twice
    assert answered(live) and len(live.api.sends()) <= 1  # told, and in one line at most


def reasons():
    """(kind, why the bot cannot read the file, how to make it so): the caption must survive each one."""
    yield from ((k, "too big", {"size": 25 * MB}) for k in ("photo", "pdf"))
    for kind in ("photo", "pdf"):
        yield kind, "download fails", {"download": RuntimeError("telegram is down")}
        yield kind, "model down", {"respond": raising(ProviderUnavailable("down"))}
        yield kind, "model refuses", {"respond": raising(LLMRefused("media_file"))}
        yield kind, "no budget", {"respond": raising(BudgetExceeded("300 calls used"))}
    yield from ((k, "capture off", {"capture": False}) for k in ("photo", "pdf", "zip", "docx"))


@pytest.mark.parametrize("place", list(PLACES))
@pytest.mark.parametrize(("kind", "why", "how"), [pytest.param(*r, id=f"{r[0]}, {r[1]}") for r in reasons()])
async def test_the_caption_of_a_file_the_bot_cannot_read_is_still_a_message(bench, kind, why, how, place):
    live, send = bench
    if "download" in how:
        live.api.session.responses["GetFile"] = how["download"]
    if "respond" in how:
        live.llm.responses["media_file"] = how["respond"]
    if how.get("capture") is False:
        await live.ctx.kv.set("asks_capture", False)
    await send(kind, place, size=how.get("size"))
    assert kept(live, await recorded(live)), live.api.texts()
    assert answered(live)


@pytest.mark.parametrize("place", PLACES)
async def test_a_sticker_is_ignored_without_a_word_or_a_trace(bench, place):
    # A sticker is ignored in silence. It carries no text and no file to read: nothing is
    # recorded, nothing is said, no model is asked.
    live, send = bench
    await send("sticker", place, caption=None)
    assert await live.ctx.items.open_items() == [] and live.api.calls == [] and live.gpt.asked() == []
