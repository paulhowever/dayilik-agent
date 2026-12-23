"""Photos and PDFs waiting for the model stay out of the bot's memory.

Held is what Telegram's file size says: the bytes in the tests are small."""

import asyncio
import base64
import gc
from copy import copy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from planner import lifecycle
from planner.features.media import MediaFeature, gate, vision
from planner.features.media.files import MB, PDF, TELEGRAM_LIMIT, FileRef
from planner.llm.base import ProviderUnavailable
from planner.services import ceilings
from planner.services.dispatch import dispatch_text
from tests.fakes import make_env, make_msg

PDF_BYTES = b"%PDF-1.4 x"
BIG = 19 * MB
ANSWER = {"doc_type": "скан", "summary": "", "items": [], "closes_item_id": None, "study": None}
NOTHING = "📄 скан\nДел не нашёл."


@pytest.fixture(autouse=True)
def _own_gate(monkeypatch):
    """The gate is the process's; a test that fails with a file inside must not block the rest. The «people» here
    are copies of the owner's context under other ids (one ctx.extras): the gate is under test, not a guest's files a
    day or his 5 MB PDF (tests/test_open_ceilings.py)."""
    monkeypatch.setattr(vision, "GATE", gate.Gate())
    monkeypatch.setattr(vision, "pdf_limit", lambda ctx: TELEGRAM_LIMIT)

    async def unlimited(*args, **kwargs):
        return ceilings.OK

    monkeypatch.setattr(ceilings, "count", unlimited)


class Box:
    """One owner's env whose model answers when told; what is downloaded and not answered yet, by file name."""

    def __init__(self, env, feature):
        self.env, self.feature = env, feature
        self.asked: list[str] = []
        self.inside: dict[str, int] = {}
        self.most = 0
        self.open = asyncio.Event()  # the model answers
        self.sizes: dict[str, int] = {}
        env.tg.download = self.download
        env.llm.providers["gigachat"].complete = self.model
        self.fail: Exception | None = None

    async def download(self, file_id):
        self.asked.append(file_id)
        self.inside[file_id] = self.sizes[file_id]
        self.most = max(self.most, sum(self.inside.values()))
        await asyncio.sleep(0)
        return PDF_BYTES + file_id.encode()

    async def model(self, req):
        if req.task != vision.TASK:
            return {"items": [], "skipped": []}
        await self.open.wait()
        for block in req.content[:-1]:
            self.inside.pop(base64.b64decode(block["source"]["data"]).removeprefix(PDF_BYTES).decode(), None)
        if self.fail is not None:
            raise self.fail
        return ANSWER

    def send(self, file_id, size=BIG, *, person=1, text="", msg_id=None):
        """A PDF of `size` from `person`, through the feature, as a task of its own (an update)."""
        self.sizes[file_id] = size
        ctx = copy(self.env.ctx)
        ctx.person = replace(ctx.person, id=person)
        msg = make_msg(text, msg_id=msg_id or 100 + len(self.sizes), thread_id=10, topic="summary", kind="doc")
        return asyncio.create_task(self.feature.handle(ctx, msg, FileRef(file_id, "document", size, PDF, "a.pdf")))

    def answers(self):
        return [m.text for m in self.env.tg.sent]


@pytest.fixture
async def box(db, clock):
    feature = MediaFeature()
    return Box(await make_env(db, clock, features=[feature]), feature)


async def _settle():
    for _ in range(200):
        await asyncio.sleep(0)
    await asyncio.sleep(0.05)
    for _ in range(50):
        await asyncio.sleep(0)


async def test_one_person_s_big_files_come_one_at_a_time_and_each_is_answered(box):
    tasks = [box.send(f"f{n}") for n in range(12)]
    await _settle()
    assert box.asked == ["f0"]  # the rest are not downloaded
    box.open.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 10)
    assert box.asked == [f"f{n}" for n in range(12)]
    assert box.most <= gate.PART and box.answers() == [NOTHING] * 12


async def test_everyone_s_files_together_stay_under_the_limit(box):
    tasks = [box.send(f"f{n}", person=1 + n % 10) for n in range(20)]
    await _settle()
    assert 2 <= len(box.inside) and sum(box.inside.values()) <= gate.TOTAL
    box.open.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 10)
    assert box.most <= gate.TOTAL and box.answers() == [NOTHING] * 20


async def test_small_photos_of_one_person_still_go_together(box):
    tasks = [box.send(f"f{n}", MB) for n in range(10)]
    await _settle()
    assert len(box.asked) == 10
    box.open.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 10)


async def test_a_photo_does_not_wait_for_other_people_s_slow_files(box):
    """Three people fill what three may take: there is still room for the owner's photo."""
    tasks = [box.send(f"g{n}", person=2 + n % 3) for n in range(30)]
    await _settle()
    tasks.append(box.send("owner", 5 * MB, person=1))
    await _settle()
    assert "owner" in box.asked
    box.open.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 10)


async def test_a_person_who_came_last_waits_one_turn_of_the_others(box):
    """Round robin: three people's long queues do not keep the fourth's file to their end."""
    tasks = [box.send(f"g{n}", person=2 + n % 3) for n in range(30)]
    await _settle()
    tasks.append(box.send("owner", BIG, person=1))
    await _settle()
    assert "owner" not in box.asked
    box.open.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 10)
    assert box.asked.index("owner") <= 6


async def test_text_does_not_wait_for_the_files(box):
    tasks = [box.send(f"f{n}") for n in range(5)]
    await _settle()
    await asyncio.wait_for(dispatch_text(box.env.ctx, make_msg("лаба 5", msg_id=900, thread_id=10, topic="summary")), 5)
    box.open.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 10)


async def test_a_file_that_waited_too_long_is_answered_and_not_downloaded(box, monkeypatch):
    monkeypatch.setattr(gate, "WAIT_SECONDS", 0.1)
    first = box.send("f0")
    await _settle()
    await asyncio.wait_for(box.send("f1"), 5)
    assert box.answers() == [vision.BUSY] and box.asked == ["f0"]
    box.open.set()
    await asyncio.wait_for(asyncio.gather(first, box.send("f2")), 5)  # it left no trace in the queue
    assert box.asked == ["f0", "f2"]


async def test_a_day_without_tokens_is_said_before_the_download(box):
    box.env.llm.paid_today = box.env.llm.paid_daily_limit
    box.open.set()
    await asyncio.wait_for(asyncio.gather(*(box.send(f"f{n}") for n in range(3))), 5)
    assert box.asked == [] and box.answers() == [vision.BUDGET] * 3


async def test_the_day_s_tokens_that_ended_while_a_file_waited_are_said_before_its_download(box):
    tasks = [box.send(f"f{n}") for n in range(2)]
    await _settle()
    box.env.llm.paid_today = box.env.llm.paid_daily_limit
    box.open.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 5)
    assert box.asked == ["f0"] and sorted(box.answers()) == sorted([NOTHING, vision.BUDGET])


async def test_a_guest_s_own_token_ceiling_is_looked_at_before_the_download(box):
    from planner.llm.base import TokenLimits

    box.env.llm.limits = TokenLimits(0, 10**9)
    box.open.set()
    await asyncio.wait_for(box.send("f0"), 5)
    assert box.asked == [] and box.answers() == [vision.BUDGET]


async def test_an_image_known_to_be_too_big_does_not_wait(box):
    first = box.send("f0")
    await _settle()
    big = FileRef("png", "document", 8 * MB, "image/png", "a.png")
    await asyncio.wait_for(box.feature.handle(box.env.ctx, make_msg("", msg_id=800, kind="doc"), big), 5)
    assert box.answers() == [vision.IMAGE_TOO_BIG]
    box.open.set()
    await first


@pytest.mark.parametrize("case", ["download", "hang", "down", "broken"])
async def test_a_failure_frees_the_place_and_is_answered(box, monkeypatch, case):
    usual = box.download

    async def download(file_id):
        if file_id == "f0" and case == "download":
            box.asked.append(file_id)
            raise OSError("network")
        if file_id == "f0" and case == "hang":
            box.asked.append(file_id)
            await asyncio.sleep(3600)
        return await usual(file_id)

    box.env.tg.download = download
    monkeypatch.setattr(vision, "DOWNLOAD_SECONDS", 0.1)
    box.fail = {"down": ProviderUnavailable("x"), "broken": RuntimeError("x")}.get(case)
    box.open.set()
    got = await asyncio.wait_for(asyncio.gather(box.send("f0"), box.send("f1"), return_exceptions=True), 5)
    told = {"download": [vision.DOWNLOAD_FAILED, NOTHING], "hang": [vision.DOWNLOAD_FAILED, NOTHING],
            "down": [vision.FAILED] * 2, "broken": [vision.FAILED] * 2}[case]
    assert sorted(box.answers()) == sorted(told) and box.asked == ["f0", "f1"]
    # a failure nobody foresaw still reaches the error handler (the owner's line), besides the answer
    assert [type(g) for g in got] == [RuntimeError if case == "broken" else type(None)] * 2


async def test_cancelled_files_free_their_places(box):
    holder, waiting, last = (box.send(f"f{n}") for n in range(3))
    await _settle()
    assert box.asked == ["f0"]
    waiting.cancel()
    holder.cancel()
    await _settle()
    assert box.asked == ["f0", "f2"]
    box.open.set()
    await asyncio.wait_for(last, 5)
    assert box.answers() == [NOTHING]


async def test_a_file_cancelled_the_moment_it_got_its_place_frees_it(box):
    g = gate.Gate()
    first = g.place(1, gate.PART)
    await first.__aenter__()

    async def take():
        async with g.place(1, gate.PART):
            pass

    second, third = asyncio.create_task(take()), asyncio.create_task(take())
    await asyncio.sleep(0)
    await first.__aexit__(None, None, None)  # the second is let in, its task has not run yet
    second.cancel()
    await asyncio.wait_for(third, 5)


async def test_an_album_takes_one_place_and_only_what_fits_one_call(box):
    """Three PDFs of 10 MB: the third would not fit the model's request (32 MB in base64), so it is said."""
    parts = []
    for n in range(3):
        box.sizes[f"a{n}"] = 10 * MB
        parts.append((make_msg("", msg_id=700 + n, thread_id=10, topic="summary", kind="doc"),
                      FileRef(f"a{n}", "document", 10 * MB, PDF, "a.pdf")))
    box.open.set()
    await box.feature.handle_album(box.env.ctx, parts)
    assert box.asked == ["a0", "a1"] and box.answers() == ["📄 скан (не взял файлов: 1)\nДел не нашёл."]


async def test_the_raw_bytes_are_gone_while_the_model_thinks(box):
    """Only the base64 waits for the answer: the raw file beside it is nearly as much again."""
    alive = SimpleNamespace(n=0)

    class Raw(bytes):
        def __new__(cls, data):
            alive.n += 1
            return super().__new__(cls, data)

        def __del__(self):
            alive.n -= 1

    async def download(file_id):
        return Raw(PDF_BYTES)

    box.env.tg.download = download
    task = box.send("f0")
    await _settle()
    assert alive.n == 0
    box.open.set()
    await task


async def test_a_failed_call_s_file_is_gone_with_its_answer(box):
    """A provider that is down: its error and the frames it went through are a cycle holding the request, and the next
    file would come in beside it (in an outage such files pile up in memory, gate or not)."""
    alive = SimpleNamespace(n=0)

    class Body:
        def __init__(self):
            alive.n += 1

        def __del__(self):
            alive.n -= 1

    async def down(req):
        body = Body()  # what the SDK sends, in a frame of the error
        raise ProviderUnavailable(str(type(body)))

    box.env.llm.providers["gigachat"].complete = down
    gc.disable()
    try:
        await asyncio.wait_for(box.send("f0"), 5)
        assert box.answers() == [vision.FAILED] and alive.n == 0
    finally:
        gc.enable()


async def test_a_file_of_unknown_size_counts_as_the_biggest(box):
    tasks = [asyncio.create_task(box.feature.handle(
        box.env.ctx, make_msg("", msg_id=600 + n, thread_id=10, topic="summary", kind="doc"),
        FileRef(f"u{n}", "document", None, PDF, "a.pdf"))) for n in range(2)]
    box.sizes |= {"u0": BIG, "u1": BIG}
    await _settle()
    assert box.asked == ["u0"]
    box.open.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 5)


async def test_the_shutdown_answers_the_waiting_files_at_once_and_lets_the_one_inside_finish(box):
    """A file let in on the 89th second could not end within lifecycle.GRACE: a deploy cut it with no answer."""
    ctx = box.env.ctx
    await box.feature.on_startup(ctx)
    tasks = [asyncio.create_task(ctx.inflight.run(box.send(f"f{n}"))) for n in range(3)]
    await _settle()
    stop = asyncio.create_task(lifecycle.shutdown(ctx))
    try:
        await _settle()
        assert box.answers() == [vision.BUSY] * 2 and box.asked == ["f0"]
        tasks.append(asyncio.create_task(ctx.inflight.run(box.send("late", person=2))))  # its update had come already
        await _settle()
        assert box.answers() == [vision.BUSY] * 3 and box.asked == ["f0"] and not stop.done()
    finally:
        box.open.set()
        await asyncio.wait_for(asyncio.gather(*tasks, stop), 10)
    assert box.answers() == [vision.BUSY] * 3 + [NOTHING]
    await asyncio.wait_for(_enter(vision.GATE), 5)  # the next start in this process finds it open


async def _enter(g):
    async with g.place(1, gate.PART):
        pass


async def test_a_file_cancelled_as_the_gate_closes_leaves_no_trace():
    g = gate.Gate()
    inside = g.place(1, gate.PART)
    await inside.__aenter__()

    waiting = asyncio.create_task(_enter(g))
    await asyncio.sleep(0)
    g.close()
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    await inside.__aexit__(None, None, None)
    assert g._held == {} and g._waiting == {}
