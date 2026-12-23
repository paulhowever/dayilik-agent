"""/subjects fix: the subjects of his open study items as his — a report first, then
«Да», one journal group /undo takes back; what the code can't tell is listed, not guessed."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType
from planner.services import chat_actions, subjects
from planner.services.chat_actions import subjects_fix
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")
STAT = "Математическая статистика"
GEO = "Вычислительная геометрия"


@pytest.fixture
async def env(db, clock):
    e = await make_env(db, clock)
    for title in (f"{STAT} (практика)", f"{GEO} (лекция)"):
        await e.ctx.items.insert(Item(type=ItemType.EVENT, title=title, topic="itmo", status=ItemStatus.ACTIVE,
                                      start_at=datetime(2026, 10, 20, 10, 0, tzinfo=MSK),
                                      meta={"source": "myitmo:1:2026-10-20"}))
    return e


async def work(env, title, subject):
    return await env.ctx.items.insert(Item(type=ItemType.TASK, title=title, topic="itmo", status=ItemStatus.ACTIVE,
                                           subject=subject))


async def test_the_report_says_what_changes_and_what_it_can_t_tell(env):
    await work(env, "стату деф", "стата")
    await work(env, "клк по вч гему", "вычгем")
    await work(env, "тв - дз4", "null")
    await work(env, "лаба 3", GEO)  # his already
    await work(env, "коллок", None)
    text, proposed = await subjects_fix.report(env.ctx)
    assert text.splitlines() == [
        "<b>Предметы открытых пунктов itmo</b>",
        "Поменяю 2: «стату деф» → стата, «клк по вч гему» → вычгем",
        "Уберу «null» у 1: «тв - дз4»",
        "Не знаю у 2: «тв - дз4», «коллок»",
    ]
    assert proposed is not None and proposed.kind == "subjects_fix"


async def test_yes_fixes_them_in_one_group_and_undo_takes_it_back(env):
    a = await work(env, "стату деф", "стата")
    b = await work(env, "тв - дз4", "null")
    reply = await chat_actions.resolve(env.ctx, await _proposed(env), True)
    assert reply.startswith("✅")
    assert [(await env.ctx.items.get(i.id)).subject for i in (a, b)] == [STAT, None]
    await env.ctx.actions.undo()
    assert [(await env.ctx.items.get(i.id)).subject for i in (a, b)] == ["стата", "null"]


async def test_nothing_to_fix_says_so(env):
    await work(env, "лаба 3", GEO)
    text, proposed = await subjects_fix.report(env.ctx)
    assert (text, proposed) == ("Предметы открытых пунктов itmo в порядке: менять нечего.", None)


async def test_subjects_lists_his_subjects_as_he_writes_them(env):
    await env.ctx.kv.set(subjects.STATE, {GEO: ["триангуляция"], STAT: ["anova", "chi2"]})
    assert (await subjects.listing(env.ctx)).splitlines() == [
        "<b>Предметы семестра</b>",
        "<b>вычгем</b> — Вычислительная геометрия (ещё: вч гем) · триангуляция",
        "<b>стата</b> — Математическая статистика · anova, chi2",
        "Своё сокращение — в «бот»: «яз это общее языкознание». Поправить предметы пунктов: /subjects fix",
    ]


async def test_a_form_kept_for_reading_is_no_abbreviation_of_his(env):
    rows = "Теория вероятностей и временные ряды"
    await env.ctx.kv.set(subjects.STATE, {rows: []})
    assert (await subjects.listing(env.ctx)).splitlines()[1] == f"<b>теорвер</b> — {rows} (ещё: ряды)"


async def test_without_classes_there_is_no_list_yet(db, clock):
    e = await make_env(db, clock)
    assert await subjects.listing(e.ctx) == "Предметов пока нет: они берутся из пар my.itmo (/myitmo)."


async def test_yes_changes_only_what_the_report_showed(env):
    """An item that came after the report is not changed by its «Да»."""
    shown = await work(env, "стату деф", "стата")
    action_id = await _proposed(env)
    later = await work(env, "клк по вч гему", "вычгем")
    assert (await chat_actions.resolve(env.ctx, action_id, True)).startswith("✅")
    assert [(await env.ctx.items.get(i.id)).subject for i in (shown, later)] == [STAT, "вычгем"]


async def test_a_long_title_is_clipped_in_the_report(env):
    await work(env, "очень " * 40 + "длинная стату деф", "стата")
    text, _ = await subjects_fix.report(env.ctx)
    assert len(text) < 300 and "…" in text


async def _proposed(env) -> int:
    _, proposed = await subjects_fix.report(env.ctx)
    assert proposed is not None
    return await env.ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, '')",
                                    (proposed.kind, proposed.arg))
