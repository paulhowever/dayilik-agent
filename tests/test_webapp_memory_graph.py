"""The memory map's data: themes with a few short
points the code makes, a guide, edges fact ↔ subject; never a note's or the profile's raw text; a fact-point is
forgotten through the journal, any other point is not forgettable here."""

from __future__ import annotations

import json
import logging

from planner.models import Item, ItemStatus, ItemType
from planner.services import memory_graph
from tests.fakes import OWNER
from tests import test_webapp_api as api
from tests.test_webapp_api import UID, STRANGER, post, put_about, row, tma

web = api.web  # the two people's server of test_webapp_api
feature_settings = api.feature_settings

LONG_NOTE = "идея: сделать бота, который сам считает расходы на кофе и пишет сводку каждое воскресенье утром"
LONG_PROFILE = "Люблю вишнёвый пирог и долгие прогулки по набережной в любую погоду"
LONG_FACT = "по средам я занят до девятнадцати, потому что веду кружок робототехники в школе рядом с домом"


async def graph(web, uid: int) -> dict:
    resp = await web.client.get("/api/memory/graph", headers=tma(uid))
    assert resp.status == 200
    return await resp.json()


def has(body: dict, tid: str) -> bool:
    return any(t["id"] == tid for t in body["themes"])


def theme(body: dict, tid: str) -> dict:
    found = [t for t in body["themes"] if t["id"] == tid]
    assert found, f"no theme {tid}"
    return found[0]


def dumped(body: dict) -> str:
    return json.dumps(body, ensure_ascii=False)


async def owner_note(ctx, text: str, msg_id: int = 1) -> None:
    await ctx.db.execute(
        "INSERT INTO messages (chat_id, msg_id, topic, date, kind, text) VALUES (?, ?, 'it', ?, 'text', ?)",
        (1, msg_id, ctx.clock.now().isoformat(), text))


async def guest_note(ctx, text: str) -> None:
    await ctx.items.insert(Item(title=text, type=ItemType.NOTE, status=ItemStatus.ACTIVE, created_at=ctx.clock.now()))


async def test_each_person_gets_only_his_own_themes_and_points(web):
    await web.ctx.kv.set("memory_facts", [{"text": "зал теперь вт и чт", "at": "2026-11-01"}])
    await web.ctx.kv.set("state:subjects", {"Матанализ": ["матан"], "Физика": []})
    await web.guest.kv.set("memory_facts", [{"text": "кофе без сахара", "at": "2026-11-03"}])
    await web.guest.kv.set("state:subjects", {"Химия": []})
    owner, guest = await graph(web, OWNER), await graph(web, UID)
    assert "Матанализ" in dumped(owner) and "зал" in dumped(owner)
    assert "Химия" not in dumped(owner) and "кофе" not in dumped(owner)
    assert "Химия" in dumped(guest) and "кофе" in dumped(guest)
    assert "Матанализ" not in dumped(guest) and "зал" not in dumped(guest)
    assert theme(guest, "study")["count"] == 1 and theme(owner, "study")["count"] == 2


async def test_a_guest_has_no_topics_theme_and_no_owner_sources(web):
    await web.ctx.topics.upsert(11, "Айти", "it")
    await web.ctx.topics.upsert(12, "Работа", "work")
    await web.guest.topics.upsert(21, "Его топик", "it")
    await web.ctx.kv.set("gym_days", ["mon", "fri"])
    put_about(web.ctx, LONG_PROFILE)
    owner, guest = await graph(web, OWNER), await graph(web, UID)
    topics = theme(owner, "topics")
    his = [x for x in await web.ctx.topics.all() if x.role not in ("general", "docs")]
    assert topics["count"] == len(his) and {"Айти", "Работа"} <= {x.name for x in his}
    assert all(p["kind"] == "topic" and p["text"] in {x.name for x in his} for p in topics["points"])
    assert "Дни зала" in [p["text"] for p in theme(owner, "habits")["points"]]  # a title, never «mon, fri»
    assert "mon" not in dumped(theme(owner, "habits"))
    assert not has(guest, "topics") and "топик" not in guest["guide"].lower()
    assert "Его топик" not in dumped(guest) and "Айти" not in dumped(guest)
    assert not has(guest, "habits")  # the owner's gym is not his


async def test_no_point_or_guide_holds_a_notes_or_the_profiles_raw_text(web):
    put_about(web.ctx, LONG_PROFILE)
    await web.ctx.kv.set("state:subjects", {"Матанализ": ["матан"]})
    await owner_note(web.ctx, LONG_NOTE)
    await owner_note(web.ctx, "матан: разобрать ряды Тейлора до пятницы и прорешать весь листок", 2)
    await guest_note(web.guest, LONG_NOTE)
    for uid, count in ((OWNER, 2), (UID, 1)):
        body = await graph(web, uid)
        for raw in (LONG_NOTE, LONG_PROFILE, "вишнёвый", "расходы на кофе", "ряды Тейлора", "набережной", "идея"):
            assert raw not in dumped(body), (uid, raw)
        assert theme(body, "notes")["count"] == count
    owner_notes = {p["text"] for p in theme(await graph(web, OWNER), "notes")["points"]}
    assert any(t.startswith("Матанализ") for t in owner_notes)  # a note's theme: the subject it names, else a month


async def test_labels_and_titles_are_short(web):
    long_subject = "Очень длинное название предмета про системы и алгоритмы обработки данных"
    await web.ctx.kv.set("state:subjects", {long_subject: []})
    await web.ctx.kv.set("memory_facts", [{"text": LONG_FACT, "at": "2026-11-01"},
                                          {"text": "пишет по вечерам " * 5, "at": "2026-11-02", "source": "inferred"}])
    await web.ctx.topics.upsert(11, "Топик с очень-очень длинным названием для проверки", "it")
    body = await graph(web, OWNER)
    assert 1 <= len(body["themes"]) <= 6 and body["guide"]
    assert len(body["guide"].splitlines()) <= 2
    for t in body["themes"]:
        assert len(t["title"]) <= 18
        assert 1 <= len(t["points"]) <= 4 and t["count"] >= len(t["points"])
        for p in t["points"]:
            assert len(p["text"]) <= 40 and p["id"] and p["kind"]
    assert LONG_FACT not in dumped(body)


async def test_a_fact_point_is_forgettable_and_others_are_not(web):
    await web.ctx.kv.set("state:subjects", {"Матанализ": ["матан"]})
    await web.ctx.kv.set("memory_facts", [{"text": "матан сдаю досрочно", "at": "2026-11-01", "tags": ["Матанализ"]}])
    body = await graph(web, OWNER)
    fact = theme(body, "facts")["points"][0]
    subject = theme(body, "study")["points"][0]
    assert fact["kind"] == "fact" and fact["forget"] is True
    assert subject["kind"] == "subject" and subject["forget"] is False
    assert [fact["id"], subject["id"]] in body["edges"]  # the fact names the subject: the code's tag


async def test_forgetting_a_fact_point_then_undo_brings_it_back(web, caplog):
    facts = [{"text": "зал теперь вт и чт", "at": "2026-11-01"},
             {"text": "пишет вечером", "at": "2026-11-02", "source": "inferred"}]
    await web.guest.kv.set("memory_facts", [dict(f) for f in facts])
    point = theme(await graph(web, UID), "noticed")["points"][0]
    with caplog.at_level(logging.INFO):
        resp = await post(web, "/api/memory", UID, {"point": point["id"]})
    assert resp.status == 200
    assert [f["text"] for f in await web.guest.kv.get("memory_facts")] == ["зал теперь вт и чт"]
    assert "вечером" not in caplog.text
    assert (await post(web, "/api/undo", UID, {})).status == 200
    assert await web.guest.kv.get("memory_facts") == facts


async def test_a_non_fact_point_cannot_be_forgotten(web):
    await web.ctx.kv.set("state:subjects", {"Матанализ": []})
    await web.ctx.kv.set("memory_facts", [{"text": "зал теперь вт и чт", "at": "2026-11-01"}])
    subject = theme(await graph(web, OWNER), "study")["points"][0]
    for bad in (subject["id"], "habit:gym_days", 5, "", None, ["fact:x"]):
        resp = await post(web, "/api/memory", OWNER, {"point": bad})
        assert resp.status == 400, bad
    assert len(await web.ctx.kv.get("memory_facts")) == 1
    assert await web.ctx.kv.get("state:subjects") == {"Матанализ": []}


async def test_a_gone_fact_point_is_409_and_another_persons_point_is_not_his(web):
    await web.ctx.kv.set("memory_facts", [{"text": "зал теперь вт и чт", "at": "2026-11-01"}])
    await web.guest.kv.set("memory_facts", [{"text": "кофе без сахара", "at": "2026-11-03"}])
    owners = theme(await graph(web, OWNER), "facts")["points"][0]["id"]
    assert (await post(web, "/api/memory", UID, {"point": owners})).status == 409
    assert len(await web.ctx.kv.get("memory_facts")) == 1 and len(await web.guest.kv.get("memory_facts")) == 1


async def test_the_graph_needs_the_signed_door_and_consent(web):
    assert (await web.client.get("/api/memory/graph")).status == 401
    assert (await web.client.get("/api/memory/graph", headers=tma(OWNER, token="999:other"))).status == 401
    assert (await web.client.get("/api/memory/graph", headers=tma(STRANGER))).status == 403
    web.users[UID] = row(UID, consent=False)
    assert (await web.client.get("/api/memory/graph", headers=tma(UID))).status == 403
    assert (await post(web, "/api/memory", UID, {"point": "fact:x"})).status == 403


async def test_an_empty_memory_has_no_themes_and_a_guide_to_start(web):
    body = await graph(web, UID)
    assert body["themes"] == [] and body["edges"] == []
    assert "запомни" in body["guide"]


def test_a_fact_is_shortened_by_rule():
    assert memory_graph.fact_label("запомни: зал теперь вт и чт") == "зал теперь вт и чт"
    short = memory_graph.fact_label(LONG_FACT)
    assert len(short) <= 40 and short.endswith("…") and LONG_FACT.startswith(short[:-1].rstrip())
    assert "https" not in memory_graph.fact_label("ссылка на матан https://example.org/very/long/path")
    assert memory_graph.fact_label("зал вт и чт.") == "зал вт и чт"
    assert memory_graph.fact_label("зал вт и чт. А в пятницу бассейн") == "зал вт и чт…"
