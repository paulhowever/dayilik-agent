"""Long records in the chat with the bot -> a .txt with [mm:ss] marks and a summary by one GigaChat call."""

import asyncio
import sys
import types

import pytest

from planner.features.media import MediaFeature, longform
from planner.features.media.files import MB, FileRef
from planner.features.media.transcribe import RecordProgress, Segment, TooLong
from planner.llm.base import ProviderUnavailable
from tests.fakes import CHAT, make_env, make_msg

BOT = 90
SEGMENTS = [Segment(0.0, 4.2, "Привет, это созвон по проекту."), Segment(65.0, 70.5, "Решили делать отчёт к пятнице."),
            Segment(3599.0, 3600.0, "Пока.")]
SUMMARY = {"points": ["созвон по проекту"], "decisions": ["делаем отчёт"],
           "tasks": [{"title": "сдать отчёт", "due": "до пятницы"}, {"title": "позвонить Ане", "due": None}]}


async def wait_jobs(ctx):
    """Wait for every running transcript job (the shutdown cancels them instead)."""
    while jobs := list(longform._jobs(ctx)):
        await asyncio.gather(*jobs, return_exceptions=True)


class FakeLong:
    """A transcriber with segments(); gate holds the decoding until the test lets it go."""

    def __init__(self, segments=SEGMENTS, *, total=None, gate: asyncio.Event | None = None) -> None:
        self.result, self.total, self.gate = list(segments), total, gate
        self.calls: list[tuple[bytes, str]] = []
        self.progress: list[RecordProgress] = []
        self.started = asyncio.Event()

    async def transcribe(self, data, *, kind):
        self.calls.append((data, kind))
        return "что у меня завтра"

    async def segments(self, data, *, kind, progress):
        self.calls.append((data, kind))
        self.progress.append(progress)
        self.started.set()
        if self.total is not None:
            progress.total = self.total
        if progress.total and progress.total > progress.limit:
            raise TooLong(progress.total)
        if self.gate is not None:
            progress.done = 30.0
            await self.gate.wait()
        return self.result


async def _env(db, clock, transcriber):
    feature = MediaFeature(transcriber=transcriber)
    env = await make_env(db, clock, features=[feature])
    await env.ctx.topics.upsert(BOT, "бот")
    env.feature = feature
    env.llm.responses["transcript_summary"] = lambda content: SUMMARY
    env.tg.files["rec"] = b"ogg-record"
    return env


def _msg(msg_id, *, kind="voice", thread_id=BOT, topic="bot", text=""):
    return make_msg(text, msg_id=msg_id, thread_id=thread_id, topic=topic, kind=kind)


async def test_long_voice_in_bot_gives_a_txt_and_a_summary(db, clock):
    tr = FakeLong()
    env = await _env(db, clock, tr)
    await env.feature.handle(env.ctx, _msg(300), FileRef("rec", "voice", 2 * MB, duration=45 * 60))
    status = env.tg.sent[0]
    assert status.text == longform.STARTED and status.reply_to == 300 and status.thread_id == BOT
    await wait_jobs(env.ctx)

    ((name, data),) = env.tg.documents
    assert name.startswith("transcript-") and name.endswith(".txt")
    text = data.decode()
    assert "[00:00] Привет, это созвон по проекту.\n[01:05] Решили делать отчёт к пятнице.\n[59:59] Пока." in text
    assert "длина 45:00" in text and "не размечено" in text  # v1: no speaker labels
    doc = env.tg.sent[1]
    assert doc.reply_to == 300 and doc.thread_id == BOT and "45:00" in doc.text

    assert [(t, dc) for t, dc, _ in env.llm.calls] == [("transcript_summary", "text")]  # ONE GigaChat call
    assert "[01:05] Решили делать отчёт к пятнице." in env.llm.calls[0][2]
    final = env.tg.messages[status.msg_id].text
    assert "<b>Главное</b>\n• созвон по проекту" in final and "<b>Решения</b>\n• делаем отчёт" in final
    assert "<b>Задачи</b>\n• сдать отчёт — до пятницы\n• позвонить Ане" in final
    assert tr.calls == [(b"ogg-record", "voice")]
    assert await env.ctx.items.by_source(CHAT, 300) == []  # the chat is never the plan


async def test_the_handler_returns_at_once_and_other_work_goes_on(db, clock):
    gate = asyncio.Event()
    tr = FakeLong(gate=gate)
    env = await _env(db, clock, tr)
    await env.feature.handle(env.ctx, _msg(301, kind="audio"), FileRef("rec", "audio", MB, "audio/mpeg", "call.mp3",
                                                                         duration=20 * 60))
    await asyncio.wait_for(tr.started.wait(), 1)  # the record is being decoded in the background
    assert env.tg.documents == [] and env.tg.sent[0].text == longform.STARTED
    (item,) = await env.ctx.intake.handle_message(make_msg("купить воду", msg_id=302))  # not blocked by the job
    assert item.title == "купить воду"
    gate.set()
    await wait_jobs(env.ctx)
    assert len(env.tg.documents) == 1


async def test_progress_line_is_edited_in_place(db, clock, monkeypatch):
    monkeypatch.setattr(longform, "PROGRESS_EVERY", 0.01)
    gate = asyncio.Event()
    env = await _env(db, clock, FakeLong(gate=gate))
    progress_shown = asyncio.Event()
    edit = env.tg.edit

    async def watching(msg_id, text, **kw):
        await edit(msg_id, text, **kw)
        if " из " in text:
            progress_shown.set()

    env.tg.edit = watching
    await env.feature.handle(env.ctx, _msg(303, kind="video"), FileRef("rec", "video", MB, "video/mp4",
                                                                         duration=45 * 60))
    status_id = env.tg.sent[0].msg_id
    await asyncio.wait_for(progress_shown.wait(), 5)  # the first edit of the progress line, not a sleep and a poll
    assert env.tg.messages[status_id].text == f"{longform.STARTED} 00:30 из 45:00"
    gate.set()
    await wait_jobs(env.ctx)
    assert "<b>Главное</b>" in env.tg.messages[status_id].text and len(env.tg.sent) == 2  # edits, no new lines


async def test_over_20_mb_asks_to_cut_it(db, clock):
    tr = FakeLong()
    env = await _env(db, clock, tr)
    await env.feature.handle(env.ctx, _msg(304, kind="audio"), FileRef("big", "audio", 25 * MB, duration=30 * 60))
    assert "больше 20 МБ" in env.tg.sent[-1].text and "Разрежь" in env.tg.sent[-1].text
    assert tr.calls == [] and longform._jobs(env.ctx) == set()


async def test_over_60_minutes_is_refused(db, clock):
    tr = FakeLong()
    env = await _env(db, clock, tr)
    await env.feature.handle(env.ctx, _msg(305, kind="video"), FileRef("rec", "video", 19 * MB, duration=61 * 60))
    assert env.tg.sent[-1].text == longform.TOO_LONG and tr.calls == [] and env.llm.calls == []


async def test_a_file_without_duration_is_refused_once_decoded(db, clock):
    env = await _env(db, clock, FakeLong(total=2 * 3600))
    await env.feature.handle(env.ctx, _msg(306, kind="doc"), FileRef("rec", "document", MB, "audio/x-m4a", "a.m4a"))
    await wait_jobs(env.ctx)
    assert env.tg.messages[env.tg.sent[0].msg_id].text == longform.TOO_LONG
    assert env.tg.documents == [] and env.llm.calls == []


async def test_summary_failure_still_sends_the_transcript(db, clock):
    env = await _env(db, clock, FakeLong())
    env.llm.fail = ProviderUnavailable("gigachat down")
    await env.feature.handle(env.ctx, _msg(307), FileRef("rec", "voice", MB, duration=10 * 60))
    await wait_jobs(env.ctx)
    assert len(env.tg.documents) == 1
    assert "Выжимку сделать не вышло" in env.tg.messages[env.tg.sent[0].msg_id].text


async def test_no_speech(db, clock):
    env = await _env(db, clock, FakeLong(segments=[]))
    await env.feature.handle(env.ctx, _msg(308), FileRef("rec", "voice", MB, duration=10 * 60))
    await wait_jobs(env.ctx)
    assert env.tg.messages[env.tg.sent[0].msg_id].text == longform.NO_SPEECH and env.tg.documents == []


async def test_records_wait_their_turn(db, clock):
    gate = asyncio.Event()
    tr = FakeLong(gate=gate)
    env = await _env(db, clock, tr)
    await env.feature.handle(env.ctx, _msg(309), FileRef("rec", "voice", MB, duration=10 * 60))
    await asyncio.wait_for(tr.started.wait(), 1)  # the first record is being decoded
    await env.feature.handle(env.ctx, _msg(310), FileRef("rec", "voice", MB, duration=10 * 60))
    second = env.tg.sent[1]
    assert second.text == longform.QUEUED and len(tr.calls) == 1  # the queue holds the second record
    gate.set()
    await wait_jobs(env.ctx)
    assert len(tr.calls) == 2 and len(env.tg.documents) == 2


async def test_shutdown_interrupts_the_job_and_says_so(db, clock):
    tr = FakeLong(gate=asyncio.Event())
    env = await _env(db, clock, tr)
    await env.feature.handle(env.ctx, _msg(311), FileRef("rec", "voice", MB, duration=10 * 60))
    await asyncio.wait_for(tr.started.wait(), 1)  # decoding has begun: the shutdown has a running job to stop
    await env.feature.on_shutdown(env.ctx)
    assert env.tg.messages[env.tg.sent[0].msg_id].text == longform.INTERRUPTED
    assert tr.progress[0].cancel.is_set() and longform._jobs(env.ctx) == set()


async def test_short_voice_in_bot_stays_a_question(db, clock):
    tr = FakeLong()
    env = await _env(db, clock, tr)
    env.llm.responses["assistant"] = lambda content: {"text": "завтра пара"}
    await env.feature.handle(env.ctx, _msg(312), FileRef("rec", "voice", 9_000, duration=3 * 60))
    assert [t for t, _, _ in env.llm.calls] == ["assistant"] and env.tg.documents == []


@pytest.mark.nonprod(plan_source="pin")
async def test_records_in_a_plan_topic_are_not_transcribed(db, clock):
    tr = FakeLong()
    env = await _env(db, clock, tr)
    await env.feature.handle(env.ctx, _msg(313, kind="doc", thread_id=10, topic="summary", text="созвон с Аней"),
                             FileRef("rec", "audio", MB, "audio/mpeg", duration=20 * 60))
    assert tr.calls == [] and env.tg.documents == []
    assert [i.title for i in await env.ctx.items.by_source(CHAT, 313)] == ["созвон с Аней"]  # the caption only


async def test_gif_animation_is_not_a_record(db, clock):
    tr = FakeLong()
    env = await _env(db, clock, tr)
    await env.feature.handle(env.ctx, _msg(314, kind="doc"), FileRef("rec", "animation", MB, "video/mp4", "a.gif.mp4"))
    assert tr.calls == [] and "фото и PDF" in env.tg.sent[-1].text  # read into the plan from «бот»: only these


async def test_whisper_segments_with_one_low_priority_thread(db, clock, monkeypatch):
    """The real WhisperTranscriber on a fake faster_whisper: marks from segment starts, length from info."""
    runs = []

    class WhisperModel:
        def __init__(self, name, *, device, compute_type, cpu_threads, num_workers, download_root):
            self.threads = cpu_threads

        def transcribe(self, audio, *, language, vad_filter):
            runs.append(audio.read())
            pieces = [types.SimpleNamespace(start=0.0, end=3.0, text=" раз "),
                      types.SimpleNamespace(start=3.0, end=4.0, text="  "),
                      types.SimpleNamespace(start=125.5, end=130.0, text=" два")]
            return iter(pieces), types.SimpleNamespace(duration=130.0 if runs[-1] != b"long" else 4000.0)

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel))
    env = await _env(db, clock, None)
    await env.feature.handle(env.ctx, _msg(315, kind="doc"), FileRef("rec", "document", MB, "audio/ogg", "r.ogg"))
    await wait_jobs(env.ctx)
    ((_, data),) = env.tg.documents
    assert data.decode().endswith("[00:00] раз\n[02:05] два\n") and "длина 02:10" in data.decode()

    env.tg.files["long"] = b"long"
    await env.feature.handle(env.ctx, _msg(316, kind="doc"), FileRef("long", "document", MB, "audio/ogg", "l.ogg"))
    await wait_jobs(env.ctx)
    assert env.tg.messages[env.tg.sent[-1].msg_id].text == longform.TOO_LONG
    await env.feature.on_shutdown(env.ctx)


async def test_without_whisper_the_owner_is_told_how_to_enable_it(db, clock, monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    env = await _env(db, clock, None)
    await env.feature.handle(env.ctx, _msg(317), FileRef("rec", "voice", MB, duration=10 * 60))
    assert "VOICE=1" in env.tg.sent[-1].text and longform._jobs(env.ctx) == set()


# --- through the dispatcher: a long audio in «бот» is a record, a short one a praise sound -------------
