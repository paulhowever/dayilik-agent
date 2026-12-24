"""planner/guards: each guard saves its example, and without it the model's answer goes through.

Every row of CASES runs twice through the real parse or chat: with all guards on it gives `saved` and the guard is
recorded; with that one guard off it gives `lost`. A guard with no row, or whose row gives the same both ways, fails."""

from __future__ import annotations

import ast
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

import pytest

from planner import guards
from planner.config import Settings
from planner.models import Item, ItemStatus, ItemType
from planner.services import assistant
from planner.settings import DEFAULT_SETTINGS
from planner.text.segment import segment_message
from tests.fakes import CHAT, make_env, make_msg
from tests.test_capture import NONE

MSK = ZoneInfo("Europe/Moscow")
PLANNER = Path(__file__).resolve().parent.parent / "planner"


@pytest.fixture
async def env(db, clock, tmp_path):
    return await make_env(db, clock, data_dir=str(tmp_path))


def _shown(item: Item) -> str:
    """«deadline | курсач | день и час»: what a guard of the parse may change."""
    at = item.start_at.astimezone(MSK) if item.start_at else None
    when = f"{at:%d.%m.%y}" + ("" if item.all_day else f" {at:%H:%M}") if at else "-"
    return f"{item.type.value} | {item.title} | {when}"


def parsed(text: str, *answers: dict[str, Any], edited: datetime | None = None, topic: str = "summary"):
    """The items the parse makes of the text when the model gives `answers` for its last line (none: silence)."""
    async def run(env) -> list[str]:
        msg, segments = make_msg(text, topic=topic, edited=edited), segment_message(text)
        full = [{"segment": segments[-1].idx, "type": "task", "title": segments[-1].text, "confidence": 0.9, **a}
                for a in answers]

        async def complete(*_: Any, **__: Any) -> dict[str, Any]:
            return {"items": full, "skipped": []}
        env.ctx.parser.llm.complete = complete
        return [_shown(d.item) for d in (await env.ctx.parser.parse(msg, segments, segments)).drafts]
    return run


def chat(said: str, /, *plan: str, skipped: str = "", **answer: Any):
    """What he is told and what is added to the plan (`plan`: its open items before) by one message in «бот».
    skipped: the line the parse finds no deed in."""
    async def run(env) -> list[str]:
        for title in plan:
            await env.ctx.items.insert(Item(type=ItemType.TASK, title=title, topic="itmo", status=ItemStatus.ACTIVE,
                                            start_at=datetime(2026, 10, 20, tzinfo=MSK), all_day=True))
        env.llm.responses["assistant"] = lambda content: {**NONE, **answer}
        if skipped:
            env.llm.rules[skipped] = None
        msg = make_msg(said, 501, topic="bot", thread_id=90)
        await assistant.reply(env.ctx, said, chat_id=CHAT, thread_id=90, reply_to=501, msg=msg)
        added = [i.title for i in await env.ctx.items.open_items() if i.title not in plan]
        first, *rest = env.tg.sent[0].text.splitlines()
        return [first, *(x for x in rest if "Не записал" in x or "не менял" in x), *(f"+ {t}" for t in added)]
    return run


def capture(lines: str, topic: str = "summary", mode: str = "yes") -> dict[str, str]:
    return {"capture": mode, "capture_topic": topic, "capture_lines": lines}


class Case(NamedTuple):
    run: Callable[[Any], Awaitable[list[str]]]
    saved: list[str]
    lost: list[str]


CASES: dict[str, Case] = {
    "title_in_his_words": Case(parsed("стату деф", {"title": "защита статистики"}),
                               ["task | стату деф | -"], ["task | защита статистики | -"]),
    "header_day": Case(parsed("чт\n- сдать отчёт", {"title": "сдать отчёт", "date": "2026-10-16"}),
                       ["task | сдать отчёт | 15.10.26"], ["task | сдать отчёт | 16.10.26"]),
    # written on 16.10, edited on 30.10: the model dates the line by the first day
    "writing_day": Case(parsed("сдать отчёт", {"date": "2026-10-16"}, edited=datetime(2026, 10, 30, 11, tzinfo=MSK)),
                        ["task | сдать отчёт | -"], ["task | сдать отчёт | 16.10.27"]),
    "last_year": Case(parsed("кр 5.01", {"type": "event", "title": "кр", "date": "2026-01-05"}),
                      ["event | кр | 05.01.27"], ["event | кр | 05.01.26"]),
    "sending_time": Case(parsed("завтра купить хлеб", {"title": "купить хлеб", "date": "2026-10-17",
                                                       "start_time": "11:00"}),
                         ["task | купить хлеб | 17.10.26"], ["task | купить хлеб | 17.10.26 11:00"]),
    "unnamed_today": Case(parsed("почитать теорию", {"date": "2026-10-16"}),
                          ["task | почитать теорию | -"], ["task | почитать теорию | 16.10.26"]),
    "week_is_no_day": Case(parsed("на этой неделе прочитать статью", {"date": "2026-10-18"}),
                           ["task | на этой неделе прочитать статью | -"],
                           ["task | на этой неделе прочитать статью | 18.10.26"]),
    "type_he_said": Case(parsed("дд по курсачу 18.11", {"type": "event", "date": "2026-11-18"}),
                         ["deadline | дд по курсачу 18.11 | 18.11.26"], ["event | дд по курсачу 18.11 | 18.11.26"]),
    "raw_deadline": Case(parsed("ЛР 2; Soft deadline 8 нояб.", {"type": "deadline", "date": "2026-11-08"},
                                topic="itmo"),
                         ["deadline | ЛР 2, мягкий дд | 08.11.26"],
                         ["deadline | ЛР 2; Soft deadline 8 нояб. | 08.11.26"]),
    "item_twice": Case(parsed("пр 20.10", {"type": "event", "title": "пр", "date": "2026-10-20"},
                              {"type": "deadline", "title": "пр", "date": "2026-10-20"}),
                       ["event | пр | 20.10.26"], ["event | пр | 20.10.26", "deadline | пр | 20.10.26"]),
    "piece_of_a_deed": Case(parsed("закинь таску, разобрать шкаф + балкон", {"title": "разобрать шкаф"},
                                   {"title": "+ балкон"}),
                            ["task | разобрать шкаф + балкон | -"],
                            ["task | разобрать шкаф | -", "task | + балкон | -"]),
    "lost_line": Case(parsed("купить хлеб"), ["task | купить хлеб | -"], []),
    # named by a part of its title, so the plan check does not see it: the claim alone is what is read
    "claims_deed": Case(chat("перенеси клк на 27.10", "клк по химии", text="Готово, перенёс."),
                        [assistant.NOT_DONE_BOARD], ["Готово, перенёс."]),
    "unlike_the_plan": Case(chat("перенеси клк на 27.10", "клк", text="Клк стоит на 27.10."),
                            ["Клк стоит на 27.10.", "План этим сообщением не менял."],
                            ["Клк стоит на 27.10."]),
    "kept_fact": Case(chat("запомни что пары начинаются в 10", text="Хорошо, учту."),
                      ["<b>Сделать?</b> запомнить: «пары начинаются в 10»"], ["Хорошо, учту."]),
    "second_request": Case(chat("перенеси клк на 27.10 и купить хлеб", "клк", action="move", action_arg="на 27.10: клк",
                                **capture("купить хлеб")),
                           ["<b>Перенести?</b> клк · вт 20.10 · itmo → на вт, 27 окт"],
                           ["<b>Перенести?</b> клк · вт 20.10 · itmo → на вт, 27 окт", "+ купить хлеб"]),
    "skipped_line": Case(chat("купить гуашь и сварить варенье", **capture("купить гуашь\nсварить варенье"),
                              skipped="сварить варенье"),
                         ["📌 купить гуашь · summary", "Не записал: «сварить варенье». Пришли отдельно.",
                          "+ купить гуашь"], ["📌 купить гуашь · summary", "+ купить гуашь"]),
    "news_of_a_move": Case(chat("клк перенесли", "клк", **capture("клк, дата уточняется", "itmo")),
                           ["<b>На какое число</b> перенести клк · вт 20.10 · itmo? Напиши день: «на 27.10», «на пт»."],
                           ["📌 клк, дата уточняется · itmo", "+ клк, дата уточняется"]),
    "news_twin": Case(chat("закрой дз вычгем", "дз вычгем", action="done", action_arg="дз вычгем",
                           **capture("дз вычгем до 24.11", "itmo")),
                      ["<b>Закрыть?</b> дз вычгем · вт 20.10"],
                      ["<b>Закрыть?</b> дз вычгем · вт 20.10", "+ дз вычгем до 24.11"]),
    "hedged_deed": Case(chat("щас позвонить маме", **capture("позвонить маме сегодня", mode="maybe")),
                        ["📌 позвонить маме сегодня · summary", "+ позвонить маме сегодня"],
                        ["Похоже на дело. Записать в план?"]),
    "note_in_his_words": Case(chat("идея: бот для зала, который сам считает подходы", **capture("идея: бот", "it")),
                              ["📝 в it: «идея: бот для зала, который сам считает подходы»",
                               "+ идея: бот для зала, который сам считает подходы"],
                              ["📝 в it: «идея: бот»", "+ идея: бот"]),
}


def test_every_guard_has_its_row_its_purpose_and_its_example():
    assert set(CASES) == set(guards.REGISTRY)
    assert all(g.purpose and g.saves for g in guards.REGISTRY.values())
    assert [n for n, c in CASES.items() if c.saved == c.lost] == []


@pytest.mark.parametrize("name", CASES)
async def test_the_guard_saves_its_example(env, name):
    with guards.recording() as fired:
        assert await CASES[name].run(env) == CASES[name].saved
    assert name in fired and set(fired) <= set(guards.REGISTRY)  # names only, never his text


@pytest.mark.parametrize("name", CASES)
async def test_without_the_guard_the_model_s_answer_goes_through(env, name):
    with guards.off(name), guards.recording() as fired:
        assert await CASES[name].run(env) == CASES[name].lost
    assert name not in fired


async def test_a_message_the_model_read_right_fires_nothing(env):
    with guards.recording() as fired:
        assert await parsed("завтра купить хлеб", {"title": "купить хлеб", "date": "2026-10-17"})(env) \
            == ["task | купить хлеб | 17.10.26"]
    assert fired == []


def test_records_nest_and_a_switch_ends_with_its_block():
    with guards.recording() as outer:
        with guards.recording() as inner:
            assert guards.lost_line(1, set())
        assert guards.claims_deed("Готово.")
        with guards.off("claims_deed"):
            assert not guards.claims_deed("Готово.")
    assert (outer, inner) == (["lost_line", "claims_deed"], ["lost_line"])
    assert guards.claims_deed("Готово.")
    with pytest.raises(KeyError), guards.off("no_such_guard"):
        pass


def test_nothing_in_the_bot_can_switch_a_guard_off():
    """No code of planner/ names the switch outside its own module, and no setting or variable names a guard."""
    users = []
    for path in PLANNER.rglob("*.py"):
        if path.parent == PLANNER / "guards":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Attribute) and node.attr in ("off", "_OFF") and isinstance(node.value, ast.Name)
                    and node.value.id in ("guards", "registry")
                    or isinstance(node, ast.ImportFrom) and (node.module or "").startswith("planner.guards")
                    and {a.name for a in node.names} & {"off", "_OFF", "registry", "*"}):
                users.append(f"{path.relative_to(PLANNER)}:{node.lineno}")
    assert users == []
    names = {*DEFAULT_SETTINGS, *Settings.model_fields}
    assert not [n for n in names if "guard" in n.lower() or n in guards.REGISTRY]


def test_the_guards_read_values_only():
    """planner/guards sits between text and services: no context, no service, no feature, no model call."""
    allowed = ("planner.guards", "planner.text", "planner.models")
    for path in (PLANNER / "guards").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert all(n.startswith(allowed) for n in names if n.startswith("planner")), (path.name, names)
