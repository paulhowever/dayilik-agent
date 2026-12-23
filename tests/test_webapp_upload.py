"""A schedule file from the Mini App's «Учёба» screen: the raw body of a
PNG, JPEG or PDF, read in memory by a background task; GET says how far it got; «Добавить» / «Не добавлять» resolve
the one stored offer. Who asks comes from initData only, the file is never kept, the log holds no name and no line."""

from __future__ import annotations

import asyncio
import io
import json
import logging
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer

from planner.features.media import MediaFeature
from planner.features.media.files import MB
from planner.features.schedule import ScheduleFeature
from planner.models import ItemStatus
from planner.services.chat_actions import memory
from planner.tenants import Tenants
from planner.webapp import upload
from planner.webapp.server import build_app
from tests.fakes import OWNER, FakeMessenger, make_env
from tests.test_study_files import JPEG_BYTES, LECTURE, PRACTICE, ZOOM, _env, _guest
from tests.test_tenants import UID, tenant_of
from tests.test_webapp_api import NOW, row, tma

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PDF = b"%PDF-1.4 fake"
ZOOM2 = "https://us02web.zoom.us/j/444555666?pwd=fakeFAKE2"  # made up
SECRET_NAME = "my-timetable-private-7f3a.png"


def _answer(study, items=()):
    return lambda content: {"doc_type": "расписание", "summary": "Пары", "items": list(items),
                            "closes_item_id": None, "study": {"links": [], "classes": [], "hide": [],
                                                              "lab_day": None, **study}}


async def _client(main):
    client = TestClient(TestServer(build_app(main, now=lambda: NOW)))
    await client.start_server()
    return client


@pytest.fixture
async def owner(db, clock):
    box = await _env(db, clock)
    client = await _client(box.ctx)
    try:
        yield SimpleNamespace(client=client, ctx=box.ctx, llm=box.llm)
    finally:
        await client.close()


async def send(client, uid, data=JPEG_BYTES, kind="image/jpeg", **headers):
    body = io.BytesIO(data) if len(data) > MB else data  # a big raw body: aiohttp's ResourceWarning
    return await client.post(upload.PATH, data=body, headers={**tma(uid), "Content-Type": kind, **headers})


async def settled(ctx):
    await ctx.extras[upload.STATE].task


async def state(client, uid):
    resp = await client.get(upload.PATH, headers=tma(uid))
    assert resp.status == 200
    return await resp.json()


async def apply(client, uid, add=True):
    return await client.post(upload.APPLY_PATH, json={"add": add}, headers=tma(uid))


def file_calls(llm):
    return [c for t, _, c in llm.calls if t == "media_file"]


# --- security -----------------------------------------------------------------------------------------------------


async def test_a_forged_init_data_is_401_before_the_body_is_read(owner, monkeypatch):
    read = []
    monkeypatch.setattr(upload, "_body", lambda *a: read.append(a))
    resp = await owner.client.post(upload.PATH, data=JPEG_BYTES, headers={
        "Authorization": "tma garbage", "Content-Type": "image/jpeg"})
    assert resp.status == 401 and not read
    assert (await owner.client.get(upload.PATH, headers={"Authorization": "tma x"})).status == 401


@pytest.mark.parametrize(("data", "kind"), [(b"hello", "text/plain"), (PNG, "application/pdf"),
                                            (b"GIF89a....", "image/png"), (JPEG_BYTES, "image/gif")])
async def test_a_type_that_is_not_the_three_or_not_its_bytes_is_415(owner, data, kind):
    resp = await send(owner.client, OWNER, data, kind)
    assert resp.status == 415
    assert not file_calls(owner.llm) and upload.STATE not in owner.ctx.extras


@pytest.mark.parametrize(("size", "kind"), [(6 * MB, "image/png"), (11 * MB, "application/pdf")])
async def test_over_the_cap_is_413_without_a_model_call(owner, size, kind):
    data = (PNG if kind == "image/png" else PDF) + b"\x00" * size
    resp = await send(owner.client, OWNER, data, kind)
    assert resp.status == 413
    assert not file_calls(owner.llm) and upload.STATE not in owner.ctx.extras


async def test_a_body_bigger_than_it_said_is_413_too(owner):
    async def body():
        yield PNG
        for _ in range(6):
            yield b"\x00" * MB

    resp = await owner.client.post(upload.PATH, data=body(), headers={**tma(OWNER), "Content-Type": "image/png"})
    assert resp.status == 413 and not file_calls(owner.llm)


async def test_a_file_over_the_json_cap_but_under_its_own_is_read(owner):
    owner.llm.responses["media_file"] = _answer({"links": [{"class": LECTURE, "url": ZOOM}]})
    resp = await send(owner.client, OWNER, PDF + b"\x00" * (2 * MB), "application/pdf")
    assert resp.status == 202 and await resp.json() == {"state": "reading"}
    await settled(owner.ctx)
    assert (await state(owner.client, OWNER))["state"] == "ready"


async def test_json_routes_still_answer_415_to_a_file(owner):
    posts = {r.resource.canonical for r in owner.client.app.router.routes()
             if r.method == "POST" and r.resource is not None}
    assert upload.PATH in posts and upload.APPLY_PATH in posts
    for path in posts - {upload.PATH}:
        resp = await owner.client.post(path, data=PNG, headers={**tma(OWNER), "Content-Type": "image/png"})
        assert resp.status == 415, path


async def test_a_second_file_while_the_first_is_read_is_409(owner):
    let_go = asyncio.Event()

    async def slow(ctx, data, media_type):
        await let_go.wait()
        return {"action": None, "lines": [], "notes": ["заметка"], "dated": 0}

    owner.ctx.study_file = slow
    assert (await send(owner.client, OWNER)).status == 202
    assert (await state(owner.client, OWNER))["state"] == "reading"
    resp = await send(owner.client, OWNER)
    assert resp.status == 409 and "Уже читаю" in (await resp.json())["error"]
    let_go.set()
    await settled(owner.ctx)
    assert (await state(owner.client, OWNER))["state"] == "ready"


async def test_the_day_s_budget_spent_is_failed_budget_and_no_call(owner, monkeypatch):
    async def spent():
        return True

    monkeypatch.setattr(owner.ctx.llm, "budget_exhausted", spent)
    assert (await send(owner.client, OWNER)).status == 202
    await settled(owner.ctx)
    assert await state(owner.client, OWNER) == {"state": "failed", "error": "budget", "dated": 0}
    assert not file_calls(owner.llm)


async def test_without_the_media_feature_the_route_is_404(db, clock):
    box = await make_env(db, clock)
    client = await _client(box.ctx)
    try:
        assert (await send(client, OWNER)).status == 404
        assert (await client.get(upload.PATH, headers=tma(OWNER))).status == 404
    finally:
        await client.close()


async def test_nothing_read_yet_is_none(owner):
    assert await state(owner.client, OWNER) == {"state": "none"}


# --- behaviour ----------------------------------------------------------------------------------------------------


async def test_two_zoom_links_are_two_lines_and_add_sets_both_with_one_resync(owner, monkeypatch):
    synced = []

    async def resync(ctx):
        synced.append(ctx)

    monkeypatch.setattr(memory, "_resync", resync)
    owner.llm.responses["media_file"] = _answer({"links": [{"class": LECTURE, "url": ZOOM},
                                                           {"class": PRACTICE, "url": ZOOM2}]})
    assert (await send(owner.client, OWNER)).status == 202
    await settled(owner.ctx)
    got = await state(owner.client, OWNER)
    assert got["state"] == "ready" and [r["text"] for r in got["lines"]] == [LECTURE, PRACTICE]
    assert "action" not in got  # the screen sends no id: the server holds it
    assert await owner.ctx.kv.get("class_links") in (None, {})
    resp = await apply(owner.client, OWNER)
    assert resp.status == 200 and LECTURE in (await resp.json())["done"]
    assert await owner.ctx.kv.get("class_links") == {LECTURE: ZOOM, PRACTICE: ZOOM2}
    assert len(synced) == 1
    assert await state(owner.client, OWNER) == {"state": "none"}  # decided: the screen starts over
    again = await apply(owner.client, OWNER)
    assert again.status == 409 and "уже решено" in (await again.json())["error"]


async def test_do_not_add_changes_nothing(owner):
    owner.llm.responses["media_file"] = _answer({"links": [{"class": LECTURE, "url": ZOOM}]})
    await send(owner.client, OWNER)
    await settled(owner.ctx)
    resp = await apply(owner.client, OWNER, add=False)
    assert resp.status == 200
    assert await owner.ctx.kv.get("class_links") in (None, {})


@pytest.mark.parametrize("body", [{}, {"add": "yes"}, {"add": 1}, []])
async def test_a_malformed_apply_is_400(owner, body):
    resp = await owner.client.post(upload.APPLY_PATH, json=body, headers=tma(OWNER))
    assert resp.status == 400


async def test_apply_with_nothing_read_is_409(owner):
    assert (await apply(owner.client, OWNER)).status == 409


async def test_a_file_with_nothing_for_the_screen_fails_empty_with_its_dated_count(owner):
    deadline = {"type": "deadline", "title": "лаба 3", "date": "2026-10-20"}
    owner.llm.responses["media_file"] = _answer({}, items=[deadline])
    await send(owner.client, OWNER)
    await settled(owner.ctx)
    assert await state(owner.client, OWNER) == {"state": "failed", "error": "empty", "dated": 1}


async def test_a_result_is_gone_after_15_minutes(owner):
    owner.llm.responses["media_file"] = _answer({"links": [{"class": LECTURE, "url": ZOOM}]})
    await send(owner.client, OWNER)
    await settled(owner.ctx)
    owner.ctx.extras[upload.STATE].at -= upload.KEEP_SECONDS + 1
    assert await state(owner.client, OWNER) == {"state": "none"}
    assert (await apply(owner.client, OWNER)).status == 409


async def _guest_app(e, t, users):
    await MediaFeature().on_startup(t)
    e.ctx.tenants = Tenants(e.ctx)
    # the access table's rows (Access.users) and the owner's context (Access.main: his settings hold the ceilings)
    t.access = SimpleNamespace(users=users, main=e.ctx)  # type: ignore[assignment]
    e.ctx.tenants.add(t)
    return await _client(e.ctx)


async def test_a_guest_without_consent_is_403(db, clock, tmp_path, monkeypatch):
    e, t, _ = await _guest(db, clock, tmp_path)
    client = await _guest_app(e, t, {UID: row(UID, consent=False)})
    read = []
    monkeypatch.setattr(upload, "_body", lambda *a: read.append(a))
    try:
        assert (await send(client, UID)).status == 403 and not read
    finally:
        await client.close()
        await t.db.close()


async def test_a_guest_of_the_group_gets_only_hide_lines(db, clock, tmp_path):
    from tests.test_study_subjects import LANG, STAT

    e, t, _ = await _guest(db, clock, tmp_path)
    client = await _guest_app(e, t, {UID: row(UID)})
    try:
        t.llm.responses["media_file"] = _answer({"links": [{"class": f"{STAT} (практика)", "url": ZOOM}],
                                                 "hide": ["иностранный язык"], "lab_day": "sat"})
        assert (await send(client, UID)).status == 202
        await settled(t)
        got = await state(client, UID)
        assert [(r["kind"], r["text"]) for r in got["lines"]] == [("hide", LANG.lower())]
        assert (await apply(client, UID)).status == 200
        assert await t.kv.get("study_hide") == [LANG.lower()]
        assert await t.kv.get("class_links") in (None, {})
        assert not file_calls(e.ctx.llm)  # his budget, not the owner's
    finally:
        await client.close()
        await t.db.close()


async def test_a_lone_guest_gets_his_classes_into_his_plan_and_nothing_of_the_file_stays(db, clock, tmp_path,
                                                                                         caplog):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path, tg=FakeMessenger(chat_id=UID), features=[ScheduleFeature()])
    client = await _guest_app(e, t, {UID: row(UID)})
    marker = b"FILE-MARKER-7f3a"
    chinese = {"title": "Китайский язык", "day": "sat", "start": "10:00", "end": "11:30"}  # made up
    try:
        t.llm.responses["media_file"] = _answer({"classes": [chinese]})
        caplog.set_level(logging.INFO)  # what the server logs (aiosqlite traces its queries at DEBUG)
        resp = await send(client, UID, JPEG_BYTES + marker, "image/jpeg",
                          **{"Content-Disposition": f'attachment; filename="{SECRET_NAME}"'})
        assert resp.status == 202
        await settled(t)
        got = await state(client, UID)
        assert [(r["head"], r["text"]) for r in got["lines"]] == [("Пара · сб 10:00–11:30", "Китайский язык")]
        assert (await apply(client, UID)).status == 200
        weekly = [i for i in await t.items.query(statuses=[ItemStatus.ACTIVE])
                  if i.title == "Китайский язык" and i.meta.get("rrule")]
        assert len(weekly) == 1
        assert await t.db.fetchval("SELECT COUNT(*) FROM messages") == 0
        for path in tmp_path.rglob("*"):
            assert not path.is_file() or marker not in path.read_bytes(), path
        logged = caplog.text
        assert "Китайский" not in logged and SECRET_NAME not in logged
        assert "study file" in logged  # its line is there: a tag, the type, the size and the outcome
    finally:
        await client.close()
        await t.db.close()


# --- ✕ per row, «Добавить» sends the rows kept ----------------------------------------------------------------

SEVEN = [{"title": f"Пара {n}", "day": day, "start": "10:00", "end": "11:30"}  # made up
         for n, day in enumerate(("mon", "tue", "wed", "thu", "fri", "sat", "sun"), 1)]


async def keep(client, uid, rows):
    return await client.post(upload.APPLY_PATH, json={"keep": rows}, headers=tma(uid))


async def test_x_on_one_of_two_links_adds_the_other_only(owner, monkeypatch):
    async def resync(ctx):
        return None

    monkeypatch.setattr(memory, "_resync", resync)
    owner.llm.responses["media_file"] = _answer({"links": [{"class": LECTURE, "url": ZOOM},
                                                           {"class": PRACTICE, "url": ZOOM2}]})
    await send(owner.client, OWNER)
    await settled(owner.ctx)
    resp = await keep(owner.client, OWNER, [1])
    assert resp.status == 200
    assert await owner.ctx.kv.get("class_links") == {PRACTICE: ZOOM2}


@pytest.fixture
async def scheduled(db, clock):
    box = await make_env(db, clock, features=[MediaFeature(), ScheduleFeature()])
    client = await _client(box.ctx)
    try:
        yield SimpleNamespace(client=client, ctx=box.ctx, llm=box.llm)
    finally:
        await client.close()


async def test_x_on_three_classes_of_seven_saves_four_at_once(scheduled):
    scheduled.llm.responses["media_file"] = _answer({"classes": SEVEN})
    await send(scheduled.client, OWNER)
    await settled(scheduled.ctx)
    got = await state(scheduled.client, OWNER)
    assert [r["text"] for r in got["lines"]] == [c["title"] for c in SEVEN]
    resp = await keep(scheduled.client, OWNER, [0, 2, 4, 6])
    assert resp.status == 200
    titles = [c["title"] for c in await scheduled.ctx.kv.get("classes")]
    assert [t for t in titles if t.startswith("Пара ")] == ["Пара 1", "Пара 3", "Пара 5", "Пара 7"]
    saves = await scheduled.ctx.db.fetchval(
        "SELECT COUNT(*) FROM journal WHERE action = 'setting' AND after LIKE '%\"classes\"%'")
    assert saves == 1


@pytest.mark.parametrize("rows", [[2], [-1], [0, 0], ["0"], [True], "0"])
async def test_a_row_not_in_the_list_is_400_and_nothing_is_decided(owner, rows):
    owner.llm.responses["media_file"] = _answer({"links": [{"class": LECTURE, "url": ZOOM},
                                                           {"class": PRACTICE, "url": ZOOM2}]})
    await send(owner.client, OWNER)
    await settled(owner.ctx)
    assert (await keep(owner.client, OWNER, rows)).status == 400
    assert (await state(owner.client, OWNER))["state"] == "ready"
    assert await owner.ctx.kv.get("class_links") in (None, {})


async def test_every_row_removed_adds_nothing(owner):
    owner.llm.responses["media_file"] = _answer({"links": [{"class": LECTURE, "url": ZOOM}]})
    await send(owner.client, OWNER)
    await settled(owner.ctx)
    assert (await keep(owner.client, OWNER, [])).status == 200
    assert await owner.ctx.kv.get("class_links") in (None, {})
    assert await state(owner.client, OWNER) == {"state": "none"}


def test_kept_rebuilds_a_groupmate_s_words_and_the_classes_kept():
    from planner.features.media import study_files
    from planner.services.chat_actions.base import Proposed

    pair = {"title": "Пара", "day": "mon", "start": "10:00", "end": "11:30"}
    found = [Proposed("setting", 'study_hide ["физра", "язык", "химия"]'),
             Proposed("add_classes", f'[{json.dumps(pair)}, {json.dumps({**pair, "day": "tue"})}]')]
    # rows: язык, химия (физра is hidden already), the two pairs
    got = study_files.kept(found, {"физра"}, [1, 3])
    assert got == [Proposed("setting", 'study_hide ["физра", "химия"]'),
                   Proposed("add_classes", json.dumps([{**pair, "day": "tue"}], ensure_ascii=False))]


# --- one /undo group for «Добавить», one quiet line in «бот» ---------------------------------------------------

BATCH = {"links": [{"class": LECTURE, "url": ZOOM}], "classes": SEVEN[:2], "lab_day": "sat"}
LINE = "📎 Из файла в «Учёбу»"


@pytest.fixture
async def batch(db, clock, monkeypatch):
    async def resync(ctx):
        return None

    monkeypatch.setattr(memory, "_resync", resync)
    box = await _env(db, clock)  # the my.itmo lessons the link names
    box.ctx.features.append(ScheduleFeature())
    await box.ctx.kv.set("lab_day", "tue")
    client = await _client(box.ctx)
    box.llm.responses["media_file"] = _answer(BATCH)
    try:
        yield SimpleNamespace(client=client, ctx=box.ctx, llm=box.llm, tg=box.tg)
    finally:
        await client.close()


async def _values(ctx):
    return [await ctx.kv.get(k) for k in ("class_links", "classes", "lab_day")]


async def test_one_undo_after_add_takes_back_the_whole_batch(batch):
    before = await _values(batch.ctx)
    await send(batch.client, OWNER)
    await settled(batch.ctx)
    assert len((await state(batch.client, OWNER))["lines"]) == 4
    assert (await apply(batch.client, OWNER)).status == 200
    after = await _values(batch.ctx)
    assert all(a != b for a, b in zip(after, before, strict=True))
    resp = await batch.client.post("/api/undo", json={}, headers=tma(OWNER))
    assert resp.status == 200
    assert await _values(batch.ctx) == before


async def test_one_undo_after_the_chat_s_yes_takes_back_the_whole_batch(batch):
    from planner.services import chat_actions
    from planner.services.chat_actions.base import Proposed

    before = await _values(batch.ctx)
    pair = {**SEVEN[0], "every": "week", "key": "file-1"}
    found = [Proposed("class_link", f"{ZOOM} {LECTURE}"), Proposed("add_classes", json.dumps([pair])),
             Proposed("setting", 'lab_day "sat"')]
    action = await chat_actions.stored(batch.ctx, chat_actions.bundle(found))
    await chat_actions.resolve(batch.ctx, action, True)
    assert await _values(batch.ctx) != before
    await batch.ctx.actions.undo_last()
    assert await _values(batch.ctx) == before


async def test_add_says_one_quiet_line_in_the_bot_chat(batch):
    await send(batch.client, OWNER)
    await settled(batch.ctx)
    await keep(batch.client, OWNER, [0, 1, 3])
    said = [s.text for s in batch.tg.sent if LINE in s.text]
    assert said == ["📎 Из файла в «Учёбу»: 1 пара, 1 ссылка, день лаб. /undo — вернуть"]


async def test_no_line_in_quiet_hours_nor_after_adding_nothing(batch):
    await send(batch.client, OWNER)
    await settled(batch.ctx)
    await keep(batch.client, OWNER, [])
    assert not [s for s in batch.tg.sent if LINE in s.text]
    batch.ctx.extras.pop(upload.STATE)
    await batch.ctx.kv.set("quiet_hours", "00:00-23:59")
    upload_limits = batch.client.app[upload.LIMITS]
    upload_limits.__init__(gap=0.0, hourly=20)  # a second file at once
    await send(batch.client, OWNER)
    await settled(batch.ctx)
    assert (await apply(batch.client, OWNER)).status == 200
    assert not [s for s in batch.tg.sent if LINE in s.text]


async def test_a_failed_quiet_line_still_answers_done_and_adds_once(batch, monkeypatch, caplog):
    async def broken(*_a, **_k):
        raise RuntimeError("network down")

    monkeypatch.setattr(batch.ctx.notifier, "send_silent", broken)
    await send(batch.client, OWNER)
    await settled(batch.ctx)
    resp = await apply(batch.client, OWNER)
    assert resp.status == 200 and "done" in await resp.json()
    assert len([c for c in await batch.ctx.kv.get("classes") if c["title"].startswith("Пара ")]) == 2
    assert "Пара 1" not in caplog.text and LECTURE not in caplog.text  # the log keeps no rows
