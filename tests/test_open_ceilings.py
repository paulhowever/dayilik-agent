"""The open entry: a guest's daily ceilings on messages and files,
his PDF up to 5 MB, the group's day of tokens that a leaving person does not lower, the events limit:* and
model:refused, /bug 2 a day while access_open is on. The switch only exists: entry stays by application. The owner is
never limited."""

from datetime import timedelta

import pytest

from planner.features.media import vision
from planner.features.media.files import MB, PDF, FileRef
from planner.llm.base import BudgetExceeded, LLMRefused
from planner.models import IncomingMessage
from planner.services import ceilings, tickets
from planner.settings import default_of, validate_setting
from planner.tenants import LEFT_TODAY, Tenants, tenant_llm
from tests.fakes import OWNER, make_env
from tests.test_guest_media import JPEG_BYTES, _photo, _with_media
from tests.test_tenants import UID, Probe, Recorder, dm, feed, live_pair, tenant_of

def test_the_monthly_tokens_of_a_guest_is_a_setting_with_a_wide_range():
    assert default_of("guest_monthly_tokens") == 1_000_000
    assert validate_setting("guest_monthly_tokens", "10000") == 10_000
    assert validate_setting("guest_monthly_tokens", "30000000") == 30_000_000
    for bad in ("9999", "30000001", "много"):
        with pytest.raises(ValueError, match="нужно число токенов от 10000 до 30000000"):
            validate_setting("guest_monthly_tokens", bad)


PDF_BYTES = b"%PDF-1.4\n" + b"0" * 64


def test_the_switch_is_off_and_the_ceilings_are_the_accepted_numbers():
    assert default_of("access_open") is False
    assert (default_of("open_daily_joins"), default_of("guest_daily_messages"), default_of("guest_daily_files")) \
        == (3, 150, 10)
    assert validate_setting("guest_daily_messages", "40") == 40
    with pytest.raises(ValueError):
        validate_setting("guest_daily_files", "0")


async def _events(ctx, kind: str) -> list[str]:
    rows = await ctx.db.fetchall("SELECT key FROM usage_events WHERE kind = ?", (kind,))
    return [r["key"] for r in rows]


# --- messages ---

async def test_the_151st_message_gets_one_line_the_152nd_silence_and_midnight_opens_again(db, clock, tmp_path):
    probe = Probe()
    e = await live_pair(db, clock, tmp_path, owner_features=[probe], tenant_features=[probe])
    try:
        for n in range(150):
            await feed(e, dm(UID, "/probe", n + 1))
        assert len(probe.seen) == 150
        before = len(e.session.sends())
        await feed(e, dm(UID, "/probe", 151))
        (line,) = e.session.sends()[before:]
        assert line.text == ceilings.DAY_DONE and line.chat_id == UID
        assert line.reply_parameters is not None and line.reply_parameters.message_id == 151  # an answer, not a push
        await feed(e, dm(UID, "/probe", 152))
        assert len(e.session.sends()) == before + 1 and len(probe.seen) == 150  # silence
        assert await _events(e.t, "limit") == ["messages"]

        clock.set(clock.now().replace(hour=0, minute=1) + timedelta(days=1))
        await feed(e, dm(UID, "/probe", 153))
        assert len(probe.seen) == 151
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_the_count_survives_a_restart(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        await e.ctx.kv.set("guest_daily_messages", 2)
        assert [await ceilings.count(t, "messages", main=e.ctx) for _ in range(2)] == [ceilings.OK] * 2
        e.ctx.extras.pop(ceilings.MEMO, None)  # a restart: only state: is left
        assert await ceilings.count(t, "messages", main=e.ctx) == ceilings.FIRST
        assert await ceilings.count(t, "messages", main=e.ctx) == ceilings.OVER
    finally:
        await t.db.close()


async def test_the_owner_is_never_limited(db, clock, tmp_path):
    probe = Probe()
    e = await live_pair(db, clock, tmp_path, owner_features=[probe], tenant_features=[probe])
    try:
        await e.ctx.kv.set("guest_daily_messages", 1)
        await e.ctx.kv.set("guest_daily_files", 1)
        for n in range(3):
            await feed(e, dm(OWNER, "/probe", n + 1))
        assert probe.seen == [OWNER] * 3
        assert await ceilings.count(e.ctx, "files", 50) == ceilings.OK
        assert await _events(e.ctx, "limit") == []
    finally:
        await e.t.db.close()
        await e.bot.session.close()


def test_forget_works_past_the_ceiling():
    """His right to leave is never behind the ceiling."""
    assert ceilings.exempt("/forget") and ceilings.exempt("/forget@planner_bot")
    assert not ceilings.exempt("/probe") and not ceilings.exempt("купить хлеб") and not ceilings.exempt(None)


# --- files: the chat and the Mini App share one count in vision ---

def _answer(content):
    return {"doc_type": "скан", "summary": "", "items": [], "closes_item_id": None}


async def test_the_11th_file_from_the_chat_or_the_mini_app_gets_one_line(db, clock, tmp_path):
    e = await _with_media(db, clock, tmp_path, {"p": JPEG_BYTES})
    e.t.llm.responses["media_file"] = _answer
    try:
        for n in range(10):
            await feed(e, _photo(n + 1))
        assert len(e.t.llm.calls) == 10
        before = len(e.session.sends())
        await feed(e, _photo(11))
        (line,) = e.session.sends()[before:]
        assert line.text == vision.FILES_DONE and len(e.t.llm.calls) == 10
        await feed(e, _photo(12))
        assert len(e.session.sends()) == before + 1  # the line once a day, as for messages
        quiet = await vision.read_bytes(e.t, JPEG_BYTES, "image/jpeg")
        assert isinstance(quiet, str) and vision.WORDS[quiet] == "files"  # the Mini App's screen still says so
        assert vision.WORDS[vision.FILES_DONE] == "files"
        assert len(e.t.llm.calls) == 10
        assert await _events(e.t, "limit") == ["files"]
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_a_guests_pdf_is_up_to_5_mb_the_owners_is_not(db, clock, tmp_path):
    e = await _with_media(db, clock, tmp_path, {"p": JPEG_BYTES})
    e.t.llm.responses["media_file"] = _answer
    big = FileRef("d", "document", 6 * MB, PDF, "lecture.pdf")
    try:
        msg = IncomingMessage(chat_id=UID, msg_id=1, thread_id=None, date=clock.now(), text="", kind="doc")
        assert await vision._read(e.t, msg, [big]) == vision.PDF_TOO_BIG
        assert await vision.read_bytes(e.t, PDF_BYTES + b"0" * (5 * MB), PDF) == vision.PDF_TOO_BIG
        assert vision.WORDS[vision.PDF_TOO_BIG] == "pdf_guest"
        assert e.t.llm.calls == []

        async def pdf(_file_id):
            return PDF_BYTES

        e.ctx.llm.responses["media_file"] = _answer
        e.ctx.tg.download = pdf
        got = await vision._read(e.ctx, msg, [big])
        assert not isinstance(got, str)  # the owner's 6 MB PDF is read as before
    finally:
        await e.t.db.close()
        await e.bot.session.close()


# --- the group's day of tokens ---

async def test_a_guests_forget_does_not_lower_the_groups_tokens_today(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    tenants = e.ctx.tenants = Tenants(e.ctx)
    t = await tenant_of(e.ctx, tmp_path)
    tenants.add(t)
    await t.usage.add_tokens(clock.today(), "m", 30_000, 5_000, task="assistant")
    assert await tenants.tokens_today() == 35_000
    await tenants.remove(UID)  # revoke, /forget, the 90-day cleanup
    assert await tenants.tokens_today() == 35_000

    again = Tenants(e.ctx)  # a restart: his base gone, the day kept in state:
    assert await again.tokens_today() == 35_000
    clock.set(clock.now() + timedelta(days=1))
    assert await again.tokens_today() == 0


async def _back(e, tenants, tmp_path):
    """UID's context again (on the base at the same path: his kept folder, or a new one after a wipe)."""
    t = await tenant_of(e.ctx, tmp_path)
    tenants.add(t)
    return t


async def test_a_kept_folder_coming_back_the_same_day_is_counted_once(db, clock, tmp_path):
    """A revoke keeps his folder; approved again the same day his base is summed again,
    so what his leave kept goes."""
    e = await make_env(db, clock, data_dir=str(tmp_path))
    tenants = e.ctx.tenants = Tenants(e.ctx)
    t = await _back(e, tenants, tmp_path)
    await t.usage.add_tokens(clock.today(), "m", 30_000, 5_000, task="assistant")
    await tenants.remove(UID)
    assert await tenants.tokens_today() == 35_000
    t = await _back(e, tenants, tmp_path)
    try:
        assert await tenants.tokens_today() == 35_000
        again = Tenants(e.ctx)  # a restart: he is approved, his base loads with the rest
        again.add(t)
        assert await again.tokens_today() == 35_000
    finally:
        await t.db.close()


async def test_a_wiped_folder_coming_back_the_same_day_keeps_his_day_without_his_id(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    tenants = e.ctx.tenants = Tenants(e.ctx)
    t = await _back(e, tenants, tmp_path)
    await t.usage.add_tokens(clock.today(), "m", 30_000, 5_000, task="assistant")
    await tenants.remove(UID)
    (tmp_path / f"{UID}.db").unlink()  # his /forget: the folder goes
    await tenants.forgot(UID)
    assert str(UID) not in str(await e.ctx.kv.get(LEFT_TODAY))  # what stays is a number, not him
    t = await _back(e, tenants, tmp_path)
    try:
        await t.usage.add_tokens(clock.today(), "m", 5_000, 0, task="assistant")
        tenants.note_tokens(5_000)
        assert await tenants.tokens_today() == 40_000
        again = Tenants(e.ctx)  # a restart with his new base loaded
        again.add(t)
        assert await again.tokens_today() == 40_000
    finally:
        await t.db.close()


async def test_a_wipe_does_not_give_him_a_new_day_of_messages(db, clock, tmp_path):
    """The counts live in the owner's base, by his id and the day, not in his own."""
    e = await make_env(db, clock, data_dir=str(tmp_path))
    await e.ctx.kv.set("guest_daily_messages", 10)
    await e.ctx.kv.set("guest_daily_files", 1)
    t = await tenant_of(e.ctx, tmp_path)
    for _ in range(10):
        await ceilings.count(t, "messages", main=e.ctx)
    assert await ceilings.count(t, "files", main=e.ctx) == ceilings.OK
    await t.db.close()
    (tmp_path / f"{UID}.db").unlink()  # /forget and a new entry: a new base
    t = await tenant_of(e.ctx, tmp_path)
    try:
        assert await ceilings.count(t, "messages", main=e.ctx) == ceilings.FIRST
        assert await ceilings.count(t, "files", main=e.ctx) == ceilings.FIRST
        assert await t.kv.get(ceilings.KEY) is None  # nothing of it in his base
        clock.set(clock.now() + timedelta(days=1))
        assert await ceilings.count(t, "messages", main=e.ctx) == ceilings.OK
        assert list((await e.ctx.kv.get(ceilings.KEY))["people"]) == [str(UID)]  # yesterday's ids are gone
    finally:
        await t.db.close()


async def test_the_shutdown_is_not_a_leave(db, clock, tmp_path):
    """close() unloads everyone at a restart: their bases are summed again then, so nothing is kept for them."""
    e = await make_env(db, clock, data_dir=str(tmp_path))
    tenants = e.ctx.tenants = Tenants(e.ctx)
    t = await tenant_of(e.ctx, tmp_path)
    tenants.add(t)
    await t.usage.add_tokens(clock.today(), "m", 1_000, 0, task="assistant")
    await tenants.close()
    assert await Tenants(e.ctx).tokens_today() == 0  # his base is not loaded here; at a real start it is


# --- events ---

class Refuser(Recorder):
    async def complete(self, req):
        req.usage = {"model": req.model, "prompt": 10, "completion": 0}
        raise LLMRefused(req.task)


async def test_a_refusal_and_a_spent_day_are_events_of_his(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        e.ctx.llm.providers = {"gigachat": Refuser()}
        llm = tenant_llm(e.ctx, t.usage, UID, note=t.metrics.note)
        with pytest.raises(LLMRefused):
            await llm.complete("assistant", {}, "text", system="s", content="c")
        assert await _events(t, "model") == ["refused"]

        e.ctx.llm.providers = {"gigachat": Recorder(tokens=50_000)}
        llm = tenant_llm(e.ctx, t.usage, UID, note=t.metrics.note)  # his model takes the owner's providers
        await llm.complete("assistant", {}, "text", system="s", content="c")
        with pytest.raises(BudgetExceeded):
            await llm.complete("assistant", {}, "text", system="s", content="c")
        assert await _events(t, "limit") == ["tokens"]
        assert await _events(e.ctx, "model") == []  # his base, not the owner's
    finally:
        await t.db.close()


# --- /bug ---

async def test_bug_is_two_a_day_while_the_entry_is_open(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        assert await tickets.daily_cap(t, e.ctx) == tickets.DAILY
        await e.ctx.kv.set("access_open", True)
        assert await tickets.daily_cap(t, e.ctx) == tickets.DAILY_OPEN == 2
        assert await tickets.daily_cap(e.ctx, e.ctx) is None  # the owner has no cap
    finally:
        await t.db.close()
