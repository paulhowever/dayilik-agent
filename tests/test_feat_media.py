"""Media feature: voice and video notes, photos and PDFs, the docs topic left alone."""

import sys

import pytest

from planner.features.media import MediaFeature
from planner.features.media.files import MB, FileRef
from planner.llm.base import BudgetExceeded, LLMError, LLMRefused, ProviderUnavailable
from planner.models import ItemStatus, ItemType
from tests.fakes import BOT_THREAD, CHAT, make_env, make_msg
from tests.test_capture import news

PDF_BYTES = b"%PDF-1.4\n1 0 obj << >> endobj\ntrailer\n%%EOF"
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 32


class FakeTranscriber:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls: list[tuple[bytes, str]] = []

    async def transcribe(self, data: bytes, *, kind: str) -> str:
        self.calls.append((data, kind))
        return self.text


async def _env(db, clock, transcriber=None):
    feature = MediaFeature(transcriber=transcriber)
    env = await make_env(db, clock, features=[feature])
    env.feature = feature
    return env


def _file_answer(items=(), closes=None, doc_type="скриншот", summary="Письмо из деканата"):
    return lambda content: {"doc_type": doc_type, "summary": summary, "items": list(items), "closes_item_id": closes}


def _item(title, *, source, type_="deadline", date=None, topic_guess="", stage=None):
    return {
        "type": type_, "title": title, "date": date, "start_time": None, "end_date": None, "end_time": None,
        "topic_guess": topic_guess, "subject": None, "stage": stage, "confidence": 0.9, "source": source,
    }


def _text_blocks(env):
    """Every text block (or plain string content) that went to the LLM."""
    texts = []
    for _task, _cls, content in env.llm.calls:
        if isinstance(content, str):
            texts.append(content)
        else:
            texts += [b["text"] for b in content if b.get("type") == "text"]
    return texts


# --- voice and video notes ------------------------------------------------------------

@pytest.mark.nonprod(plan_source="pin")
async def test_voice_becomes_items(db, clock):
    tr = FakeTranscriber("лаба 3 вычгем / дз стата")
    env = await _env(db, clock, tr)
    env.tg.files["v1"] = b"OggS-voice"
    await env.feature.handle(env.ctx, make_msg("", msg_id=5, kind="voice"), FileRef("v1", "voice", 12_000))

    items = await env.ctx.items.by_source(CHAT, 5)
    assert [i.title for i in items] == ["лаба 3 вычгем", "дз стата"]
    assert env.tg.reactions == [(5, "👌")]  # taken at once, one reaction for the message
    assert tr.calls == [(b"OggS-voice", "voice")]
    stored = await env.ctx.messages.get(CHAT, 5)
    assert stored["kind"] == "voice" and stored["transcript"] == "лаба 3 вычгем / дз стата"
    assert env.llm.calls[0][:2] == ("parse", "text") and "лаба 3 вычгем" in env.llm.calls[0][2]


async def test_video_note_becomes_event_receipt(db, clock):
    """A video note sent to «бот» with news in it: capture files it into work, the receipt comes back to «бот»."""
    env = await _env(db, clock, FakeTranscriber("созвон в среду в 15:00"))
    env.llm.rules = {"созвон": {"type": "event", "date": "2026-10-21", "start_time": "15:00"}}
    env.llm.responses["assistant"] = news(topic="work", lines="созвон в среду в 15:00")
    env.tg.files["vn"] = b"mp4"
    await env.feature.handle(env.ctx, make_msg("", msg_id=6, thread_id=BOT_THREAD, topic="bot", kind="video_note"),
                             FileRef("vn", "video_note", 300_000))
    (item,) = await env.ctx.items.by_source(CHAT, 6)
    assert item.type == ItemType.EVENT and item.topic == "work"
    receipt = env.tg.sent[-1]
    assert "ср 21.10 15:00" in receipt.text and receipt.thread_id == BOT_THREAD and receipt.reply_to == 6
    assert (await env.ctx.messages.get(CHAT, 6))["kind"] == "video_note"


async def test_voice_over_20_mb_is_rejected_politely(db, clock):
    tr = FakeTranscriber("не должно дойти")
    env = await _env(db, clock, tr)
    await env.feature.handle(env.ctx, make_msg("", msg_id=9, kind="voice"), FileRef("big", "voice", 25 * MB))
    assert "20 МБ" in env.tg.sent[-1].text and env.tg.sent[-1].reply_to == 9
    assert tr.calls == [] and env.llm.calls == []


async def test_missing_whisper_is_reported_once(db, clock, monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)  # import fails like an absent extra
    env = await _env(db, clock)
    env.tg.files["v"] = b"ogg"
    for msg_id in (10, 11):
        await env.feature.handle(env.ctx, make_msg("", msg_id=msg_id, kind="voice"), FileRef("v", "voice", 100))
    notices = [s for s in env.tg.sent if "uv sync --extra voice" in s.text]
    assert len(notices) == 1 and notices[0].reply_to == 10
    assert env.llm.calls == [] and await env.ctx.items.by_source(CHAT, 10) == []


@pytest.mark.nonprod(plan_source="pin")
async def test_forwarded_voice_keeps_source(db, clock):
    env = await _env(db, clock, FakeTranscriber("забрать посылку"))
    env.tg.files["v"] = b"ogg"
    await env.feature.handle(env.ctx, make_msg("", msg_id=12, kind="voice", forward_from="Мама"),
                             FileRef("v", "voice", 100))
    (item,) = await env.ctx.items.by_source(CHAT, 12)
    assert item.meta["forward_from"] == "Мама"
    assert "Переслано от: Мама" in env.llm.calls[-1][2]


@pytest.mark.nonprod(plan_source="pin")
async def test_voice_without_items_shows_transcript(db, clock):
    env = await _env(db, clock, FakeTranscriber("просто мысли вслух"))
    env.llm.rules = {"мысли": None}
    env.tg.files["v"] = b"ogg"
    await env.feature.handle(env.ctx, make_msg("", msg_id=13, kind="voice"), FileRef("v", "voice", 100))
    assert env.tg.cards() == []
    assert "просто мысли вслух" in env.tg.sent[-1].text and "Дел не нашёл" in env.tg.sent[-1].text


# --- photos, screenshots, PDF ----------------------------------------------------------

async def test_close_id_outside_open_items_is_ignored(db, clock):
    env = await _env(db, clock)
    env.llm.responses["media_file"] = _file_answer(closes=999)
    env.tg.files["pdf"] = PDF_BYTES
    await env.feature.handle(env.ctx, make_msg("", msg_id=22, kind="doc"),
                             FileRef("pdf", "document", 2_000, "application/pdf", "Scan.pdf"))
    last = env.tg.sent[-1]
    assert last.buttons() == [] and "Дел не нашёл" in last.text


async def test_screenshot_items_are_tracked_with_caption_first(db, clock):
    env = await _env(db, clock)
    env.llm.responses["media_file"] = _file_answer([
        _item("сдать отчёт по практике", source="сдать отчёт до 23 октября", date="2026-10-23", topic_guess="itmo"),
    ])
    env.tg.files["ph"] = JPEG_BYTES
    msg = make_msg("это важно, до пятницы", msg_id=23, kind="photo", forward_from="Деканат")
    await env.feature.handle(env.ctx, msg, FileRef("ph", "photo", 50_000, "image/jpeg"))

    (item,) = await env.ctx.items.by_source(CHAT, 23)
    assert item.type == ItemType.DEADLINE and item.topic == "itmo" and item.status == ItemStatus.ACTIVE
    assert item.meta["via"] == "image" and item.meta["forward_from"] == "Деканат"
    assert env.tg.reactions == [(23, "👌")]

    content = env.llm.calls[-1][2]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/jpeg"
    text = content[1]["text"]
    assert text.startswith("Подпись к файлу (важнее содержимого файла):\nэто важно, до пятницы")
    assert "Переслано от: Деканат" in text and "пт 23.10.2026" in text
    assert (await env.ctx.messages.get(CHAT, 23))["kind"] == "photo"


async def test_model_dates_are_validated_in_code(db, clock):
    env = await _env(db, clock)
    env.llm.responses["media_file"] = _file_answer([
        _item("оплатить интернет", source="оплатить до 10 октября", date="2025-10-10"),  # wrong year from the model
        _item("бессмыслица", source="?", date="не дата"),
    ])
    env.tg.files["ph"] = JPEG_BYTES
    await env.feature.handle(env.ctx, make_msg("", msg_id=24, kind="photo"), FileRef("ph", "photo", 1_000))
    rent, junk = await env.ctx.items.by_source(CHAT, 24)
    assert rent.start_at.date().isoformat() == "2027-10-10"  # no year in the source: nearest future date
    assert junk.start_at is None


async def test_card_number_in_caption_never_reaches_llm(db, clock):
    env = await _env(db, clock)
    env.llm.responses["media_file"] = _file_answer()
    env.tg.files["ph"] = JPEG_BYTES
    caption = "оплатить картой 4276 1600 1234 5678, код подтверждения 482913"
    msg = make_msg(caption, msg_id=25, kind="photo", forward_from="Банк 5536 9137 0000 0004")
    await env.feature.handle(env.ctx, msg, FileRef("ph", "photo", 1_000))
    texts = _text_blocks(env)
    assert texts and all("4276" not in t and "482913" not in t and "5536" not in t for t in texts)
    assert "[карта]" in texts[0] and "[код]" in texts[0]


@pytest.mark.nonprod(plan_source="pin")
async def test_llm_failure_falls_back_to_caption(db, clock):
    env = await _env(db, clock)
    env.llm.fail = ProviderUnavailable("down")
    env.tg.files["ph"] = JPEG_BYTES
    await env.feature.handle(env.ctx, make_msg("лаба 5", msg_id=26, kind="photo"), FileRef("ph", "photo", 1_000))
    assert any("Не смог разобрать файл" in s.text for s in env.tg.sent)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 26)] == ["лаба 5"]


async def test_budget_exceeded_on_file(db, clock):
    env = await _env(db, clock)
    env.llm.fail = BudgetExceeded("limit")
    env.tg.files["ph"] = JPEG_BYTES
    await env.feature.handle(env.ctx, make_msg("", msg_id=27, kind="photo"), FileRef("ph", "photo", 1_000))
    assert "лимит" in env.tg.sent[-1].text and env.tg.cards() == []


async def test_unsupported_image_format(db, clock):
    env = await _env(db, clock)
    env.tg.files["heic"] = b"\x00\x00\x00\x18ftypheic"
    await env.feature.handle(env.ctx, make_msg("", msg_id=28, kind="doc"),
                             FileRef("heic", "document", 1_000, "image/heic", "IMG_0001.HEIC"))
    assert "формат не читаю" in env.tg.sent[-1].text and env.llm.calls == []


async def test_big_image_is_not_sent(db, clock):
    env = await _env(db, clock)
    await env.feature.handle(env.ctx, make_msg("", msg_id=29, kind="doc"),
                             FileRef("png", "document", 8 * MB, "image/png", "screen.png"))
    assert "5 МБ" in env.tg.sent[-1].text and env.llm.calls == []


@pytest.mark.nonprod(plan_source="pin")
async def test_unknown_document_uses_caption_only(db, clock):
    env = await _env(db, clock)
    await env.feature.handle(env.ctx, make_msg("прочитать договор", msg_id=31, kind="doc"),
                             FileRef("docx", "document", 1_000, "application/msword", "dogovor.doc"))
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 31)] == ["прочитать договор"]
    assert env.llm.calls[-1][0] == "parse"


# --- docs topic ------------------------------------------------------------------------

async def _no_download(file_id):
    raise AssertionError("docs files must not be downloaded")


async def test_docs_files_are_not_touched_at_all(db, clock):
    """The bot has no access to docs — no download, no LLM, not even a file index."""
    env = await _env(db, clock, FakeTranscriber("не должно вызываться"))
    env.tg.download = _no_download
    await env.feature.handle(env.ctx,
                             make_msg("скан #Паспорт #виза", msg_id=40, thread_id=30, topic="docs", kind="doc"),
                             FileRef("f1", "document", 1_000, "application/pdf", "Passport_Scan.pdf"))
    await env.feature.handle(env.ctx, make_msg("", msg_id=42, thread_id=30, topic="docs", kind="voice"),
                             FileRef("f3", "voice", 1_000))
    assert env.llm.calls == [] and env.tg.sent == [] and env.feature.transcriber.calls == []
    assert await env.ctx.messages.get(CHAT, 40) is None


async def test_docs_text_is_neither_indexed_nor_parsed(db, clock):
    env = await _env(db, clock)
    await env.ctx.intake.handle_message(make_msg("Реквизиты ИП #реквизиты\nИНН 7700000000", msg_id=43,
                                                 thread_id=30, topic="docs"))
    assert env.llm.calls == [] and env.tg.cards() == []
    assert await env.ctx.messages.get(CHAT, 43) is None


async def test_reminds_is_a_store_the_bot_does_not_touch(db, clock):
    """«reminds» is the owner's store, like docs — nothing is stored, parsed, read or answered."""
    from planner.topics import IGNORED_ROLES, topic_role

    assert topic_role("reminds") == "reminds" and "reminds" in IGNORED_ROLES
    env = await _env(db, clock, FakeTranscriber("не должно вызываться"))
    env.tg.download = _no_download
    await env.ctx.intake.handle_message(make_msg("купить молоко завтра", msg_id=44, thread_id=31, topic="reminds"))
    await env.feature.handle(env.ctx, make_msg("", msg_id=45, thread_id=31, topic="reminds", kind="voice"),
                             FileRef("f4", "voice", 1_000))
    assert env.llm.calls == [] and env.tg.sent == [] and env.tg.cards() == []
    assert await env.ctx.messages.get(CHAT, 44) is None and await env.ctx.items.by_source(CHAT, 44) == []


@pytest.mark.parametrize(("data", "expected"), [
    (PDF_BYTES, "application/pdf"), (JPEG_BYTES, "image/jpeg"), (b"\x89PNG\r\n\x1a\nxxxx", "image/png"),
    (b"GIF89a....", "image/gif"), (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"), (b"PK\x03\x04", None),
])
def test_sniff_media_type(data, expected):
    from planner.features.media.files import sniff_media_type

    assert sniff_media_type(data) == expected


def test_feature_is_loadable_with_help():
    from planner.features import load_features

    (feature,) = load_features(("media",))
    assert feature.name == "media" and not any("/doc" in line for line in feature.help())


async def test_whisper_load_failure_is_reported(db, clock, monkeypatch):
    from planner.features.media import transcribe

    def broken(*args):
        raise OSError("model download failed")

    monkeypatch.setattr(transcribe, "WhisperTranscriber", broken)
    env = await _env(db, clock)
    env.tg.files["v"] = b"ogg"
    await env.feature.handle(env.ctx, make_msg("", msg_id=14, kind="voice"), FileRef("v", "voice", 100))
    assert "Не смог расшифровать" in env.tg.sent[-1].text and env.llm.calls == []


@pytest.mark.nonprod(plan_source="pin")
async def test_whisper_loaded_once_with_settings(db, clock, monkeypatch):
    import types

    loads, runs = [], []

    class WhisperModel:
        def __init__(self, name, *, device, compute_type, cpu_threads, num_workers, download_root):
            loads.append((name, device, compute_type, cpu_threads, num_workers, download_root))

        def transcribe(self, audio, *, language, vad_filter):
            runs.append((audio.read(), language))
            return iter([types.SimpleNamespace(text=" купить "), types.SimpleNamespace(text="хлеб ")]), None

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel))
    env = await _env(db, clock)
    env.tg.files["v"] = b"ogg-bytes"
    for msg_id in (15, 16):
        await env.feature.handle(env.ctx, make_msg("", msg_id=msg_id, kind="voice"), FileRef("v", "voice", 100))
    assert loads == [("small", "cpu", "int8", 1, 1, "data/hf")]  # one thread; the model cache on the data volume
    assert runs == [(b"ogg-bytes", "ru"), (b"ogg-bytes", "ru")]
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 16)] == ["купить хлеб"]


# --- regressions --------------------------------------------------------------------

@pytest.mark.parametrize("case", ["too_big", "download", "unknown", "big_after_download"])
@pytest.mark.nonprod(plan_source="pin")
async def test_caption_survives_an_unreadable_file(db, clock, case):
    """A big, unknown or undownloadable file still turns its caption into an item."""
    env = await _env(db, clock)
    file = {
        "too_big": FileRef("ph", "photo", 25 * MB),
        "download": FileRef("missing", "photo", 1_000),
        "unknown": FileRef("heic", "document", 1_000, "image/heic", "IMG.HEIC"),
        "big_after_download": FileRef("png", "document", None, "image/png", "screen.png"),
    }[case]
    env.tg.files.update({"heic": b"\x00\x00\x00\x18ftypheic", "png": b"\x89PNG\r\n\x1a\n" + b"\x00" * (6 * MB)})
    await env.feature.handle(env.ctx, make_msg("лаба 6 сдать", msg_id=71, kind="photo"), file)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 71)] == ["лаба 6 сдать"]
    assert not any(t == "media_file" for t, _, _ in env.llm.calls)


@pytest.mark.parametrize("case", ["download", "broken"])
@pytest.mark.nonprod(plan_source="pin")
async def test_caption_survives_an_unreadable_xlsx(db, clock, case):
    env = await _env(db, clock)
    if case == "broken":
        env.tg.files["x"] = b"not a zip"
    await env.feature.handle(env.ctx, make_msg("план на неделю", msg_id=72, kind="doc"),
                             FileRef("x", "document", 1_000, None, "plan.xlsx"))
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 72)] == ["план на неделю"]


async def test_voice_without_whisper_gets_a_reaction_and_a_daily_notice(db, clock, monkeypatch):
    """With VOICE=0 every voice message is acknowledged; the Docker hint comes once a day."""
    from datetime import timedelta

    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    env = await _env(db, clock)
    for msg_id in (80, 81):
        await env.feature.handle(env.ctx, make_msg("", msg_id=msg_id, kind="voice"), FileRef("v", "voice", 100))
    env.clock.set(env.clock.now() + timedelta(days=1))
    await env.feature.handle(env.ctx, make_msg("", msg_id=82, kind="voice"), FileRef("v", "voice", 100))
    assert [r for r in env.tg.reactions if r[0] in (80, 81, 82)] == [(80, "🙈"), (81, "🙈"), (82, "🙈")]
    notices = [s for s in env.tg.sent if "VOICE=1" in s.text]
    assert [n.reply_to for n in notices] == [80, 82] and "docker compose up -d --build" in notices[0].text


@pytest.mark.parametrize(("data", "mime"), [
    (b"GIF89a" + b"\x00" * 16, "image/gif"), (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
])
async def test_gif_and_webp_are_refused_honestly(db, clock, data, mime):
    """Not every vision provider reads GIF/WebP: an honest refusal, no LLM call."""
    env = await _env(db, clock)
    env.tg.files["f"] = data
    await env.feature.handle(env.ctx, make_msg("", msg_id=73, kind="doc"), FileRef("f", "document", 1_000, mime, "a"))
    assert "формат не читаю" in env.tg.sent[-1].text and env.llm.calls == []


@pytest.mark.parametrize(("exc", "notice"), [
    (LLMRefused("media_file"), "Не смог прочитать файл"),
    (LLMError("anthropic status 400"), "Не смог прочитать файл"),
    (ProviderUnavailable("all providers failed"), "сервис недоступен"),
])
@pytest.mark.nonprod(plan_source="pin")
async def test_vision_errors_are_told_apart_and_caption_is_parsed(db, clock, exc, notice):
    env = await _env(db, clock)
    env.llm.fail = exc
    env.tg.files["ph"] = JPEG_BYTES
    await env.feature.handle(env.ctx, make_msg("лаба 7", msg_id=74, kind="photo"), FileRef("ph", "photo", 1_000))
    assert any(notice in s.text for s in env.tg.sent)
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 74)] == ["лаба 7"]


# --- before VOICE=1: length limit, queue, the chat with the bot ---------------------------

async def test_voice_over_10_minutes_is_refused_before_download(db, clock):
    tr = FakeTranscriber("не должно дойти")
    env = await _env(db, clock, tr)
    await env.feature.handle(env.ctx, make_msg("", msg_id=90, kind="voice"),
                             FileRef("missing", "voice", 900_000, duration=11 * 60))
    assert "длиннее 10 минут" in env.tg.sent[-1].text and env.tg.sent[-1].reply_to == 90
    assert tr.calls == [] and env.llm.calls == []


@pytest.mark.nonprod(plan_source="pin")
async def test_voice_of_10_minutes_still_works(db, clock):
    env = await _env(db, clock, FakeTranscriber("дз стата"))
    env.tg.files["v"] = b"ogg"
    await env.feature.handle(env.ctx, make_msg("", msg_id=91, kind="voice"), FileRef("v", "voice", 1_000, duration=600))
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 91)] == ["дз стата"]


@pytest.mark.parametrize(("topic", "thread_id"), [("bot", 90), ("private", None)])
async def test_voice_in_the_chat_with_the_bot_is_a_question_not_plan(db, clock, topic, thread_id):
    env = await _env(db, clock, FakeTranscriber("что у меня завтра"))
    await env.ctx.topics.upsert(90, "бот")
    env.llm.responses["assistant"] = lambda content: {"text": "завтра пара в 10:00"}
    env.tg.files["v"] = b"ogg"
    await env.feature.handle(env.ctx, make_msg("", msg_id=92, thread_id=thread_id, topic=topic, kind="voice"),
                             FileRef("v", "voice", 1_000, duration=5))
    assert [t for t, _, _ in env.llm.calls] == ["assistant"]
    assert "что у меня завтра" in str(env.llm.calls[0][2])
    assert env.tg.sent[-1].text.startswith("завтра пара") and env.tg.sent[-1].reply_to == 92
    assert await env.ctx.items.by_source(CHAT, 92) == []


async def test_files_in_the_chat_with_the_bot_get_the_hint_with_capture_off(db, clock):
    env = await _env(db, clock)
    await env.ctx.kv.set("asks_capture", False)  # on: photos and PDFs are recorded (tests/test_feed.py)
    await env.feature.handle(env.ctx, make_msg("", msg_id=93, thread_id=90, topic="bot", kind="photo"),
                             FileRef("ph", "photo", 1_000))
    assert "в план не попадают" in env.tg.sent[-1].text and env.llm.calls == []


async def test_transcriptions_run_one_at_a_time(db, clock):
    import asyncio

    class Slow:
        def __init__(self) -> None:
            self.running = self.peak = 0

        async def transcribe(self, data, *, kind):
            self.running += 1
            self.peak = max(self.peak, self.running)
            await asyncio.sleep(0.01)
            self.running -= 1
            return "купить хлеб"

    tr = Slow()
    env = await _env(db, clock, tr)
    env.tg.files["v"] = b"ogg"
    await asyncio.gather(*(env.feature.handle(env.ctx, make_msg("", msg_id=n, kind="voice"), FileRef("v", "voice", 9))
                           for n in (94, 95, 96)))
    assert tr.peak == 1
