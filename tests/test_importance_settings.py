"""Importance settings: the level's settings — the days a high deadline is reminded
(important_offsets) and the kinds that are high by themselves (important_kinds) — and the Sunday line «Важных N»."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from planner.features.proactive import ProactiveFeature
from planner.features.proactive.deadlines import due_deadlines
from planner.features.proactive.weekly import run_weekly
from planner.models import Item, ItemStatus, ItemType
from planner.services.parse import Draft
from planner.settings import REGISTRY, default_of, kind_of, validate_setting
from planner.text import importance
from planner.text.segment import Segment
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")
SUN = date(2026, 10, 18)


def _at(day: date) -> datetime:
    return datetime.combine(day, time(0), tzinfo=MSK)


@pytest.fixture
async def env(db, clock):
    e = await make_env(db, clock, features=[ProactiveFeature()])
    e.clock.set(datetime.combine(SUN, time(18), tzinfo=MSK))
    return e


async def _high(ctx, n: int, *, dated: bool = True, start: int = 0) -> None:
    for k in range(start, start + n):
        await ctx.items.insert(Item(type=ItemType.TASK, title=f"важное дело {k}", status=ItemStatus.ACTIVE,
                                    topic="summary", start_at=_at(SUN + timedelta(days=k + 1)) if dated else None,
                                    all_day=dated, meta={importance.KEY: importance.HIGH}))


def test_the_level_keys_are_on_the_time_screen_with_their_forms():
    assert REGISTRY["important_offsets"].screen == "time" and kind_of(REGISTRY["important_offsets"]) == "days"
    assert REGISTRY["important_kinds"].screen == "time" and kind_of(REGISTRY["important_kinds"]) == "list"
    assert default_of("important_offsets") == [14, 7, 3, 2, 1, 0]
    assert default_of("important_kinds") == ["экзамен", "зачёт", "защита", "кр", "собес"]


def test_the_kinds_take_only_known_words():
    assert validate_setting("important_kinds", "экзамен, зачет,собеседование") == ["экзамен", "зачёт", "собес"]
    assert validate_setting("important_kinds", "off") == []
    with pytest.raises(ValueError, match="экзамен"):
        validate_setting("important_kinds", "лаба")
    assert validate_setting("important_offsets", "14,2,0") == [14, 2, 0]


@pytest.mark.parametrize("text, kinds, level", [
    ("экзамен по стате 12.12", ["экзамен"], "high"),
    ("экзамен по стате 12.12", ["зачёт", "кр"], None),
    ("собеседование в чт 14:00", ["собес"], "high"),
    ("собес в чт", ["экзамен"], None),
    ("защита лабы 3 в чт", ["защита"], "high"),
    ("кр по матану", [], None),
])
def test_a_kind_is_high_only_while_it_is_in_the_list(text, kinds, level):
    assert importance.of_kind(text, kinds) == level


async def test_the_parser_reads_his_kinds(env):
    def draft(text):
        return Draft(Segment(idx=0, text=text, hash="h"), Item(type=ItemType.TASK, title=text, topic="summary"), 1.0)

    on = draft("экзамен по стате 12.12")
    env.ctx.parser._importance([on])  # the parser's level step on a ready draft
    assert on.item.meta.get(importance.KEY) == importance.HIGH
    await env.ctx.kv.set("important_kinds", ["собес"])
    off = draft("экзамен по стате 12.12")
    env.ctx.parser._importance([off])
    assert importance.KEY not in off.item.meta


async def test_a_high_deadline_follows_his_important_offsets(env):
    await env.ctx.kv.set("deadline_offsets", [])
    await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title="курсач", status=ItemStatus.ACTIVE, topic="itmo",
                                    start_at=_at(SUN + timedelta(days=5)), all_day=True,
                                    meta={importance.KEY: importance.HIGH}))
    assert await due_deadlines(env.ctx, SUN) == []  # 5 is not among 14, 7, 3, 2, 1, 0
    await env.ctx.kv.set("important_offsets", [5])
    assert [left for _, left in await due_deadlines(env.ctx, SUN)] == [5]


async def _week(ctx) -> None:
    """An ordinary deed today: the week is not quiet, so the summary goes out whatever the level's lines say."""
    await ctx.items.insert(Item(type=ItemType.TASK, title="обычное дело", status=ItemStatus.ACTIVE, topic="summary",
                                start_at=_at(SUN), all_day=True))


async def test_six_high_deeds_bring_the_line_and_five_do_not(env):
    await _week(env.ctx)
    await _high(env.ctx, 5)
    summary_id, _ = await run_weekly(env.ctx)
    assert "Важных" not in env.tg.messages[summary_id].text
    await _high(env.ctx, 1, start=5)
    summary_id, _ = await run_weekly(env.ctx)
    assert "Важных 6 — может, что-то уже не горит? /dd важное" in env.tg.messages[summary_id].text


async def test_undated_high_deeds_are_not_counted_while_the_switch_is_off(env):
    """The undated rule: «Важных N» counts dated deeds only; six undated ones say nothing, not even a count."""
    await _week(env.ctx)
    await _high(env.ctx, 5)
    await _high(env.ctx, 3, dated=False, start=5)
    summary_id, _ = await run_weekly(env.ctx)
    assert "Важных" not in env.tg.messages[summary_id].text


async def test_undated_high_deeds_alone_send_nothing_on_sunday(env):
    await _high(env.ctx, 6, dated=False)
    assert await run_weekly(env.ctx) == (None, None)
    assert env.tg.sent == []


async def test_the_count_never_sends_a_summary_by_itself(env):
    await _high(env.ctx, 6)  # all next week: this week is quiet
    assert await run_weekly(env.ctx) == (None, None)
    assert env.tg.sent == []


async def test_a_huge_stored_offset_does_not_break_the_deadlines(env):
    await env.ctx.kv.set("important_offsets", [10**9])  # raw in the base, past the /settings rule
    assert await due_deadlines(env.ctx, SUN) == []


# --- «важное без даты», one switchable line on Sunday ---------------------------

async def _undated(ctx, title: str, level: str | None = importance.HIGH) -> None:
    await ctx.items.insert(Item(type=ItemType.TASK, title=title, status=ItemStatus.ACTIVE, topic="summary",
                                meta={importance.KEY: level} if level else {}))


async def test_the_undated_line_is_off_by_default(env):
    assert default_of("important_undated_weekly") is False
    assert REGISTRY["important_undated_weekly"].screen == ""  # «все настройки», not the guest's «Время»
    await _week(env.ctx)
    await _undated(env.ctx, "позвонить бабушке")
    summary_id, _ = await run_weekly(env.ctx)
    assert "бабушке" not in env.tg.messages[summary_id].text and "без даты" not in env.tg.messages[summary_id].text


async def test_on_it_is_one_line_of_three_and_the_rest_counted(env):
    await env.ctx.kv.set("important_undated_weekly", True)
    for k in range(5):
        await _undated(env.ctx, f"важное {k} <b>")
    await _undated(env.ctx, "обычное без даты", None)
    await _undated(env.ctx, "не горит без даты", importance.LOW)
    summary_id, _ = await run_weekly(env.ctx)  # a quiet week otherwise: the line alone sends the summary
    lines = [line for line in env.tg.messages[summary_id].text.splitlines() if "без даты" in line]
    assert lines == ["Важное без даты: важное 0 &lt;b&gt;, важное 1 &lt;b&gt;, важное 2 &lt;b&gt; и ещё 2"]


async def test_a_dated_high_deed_is_not_in_the_undated_line(env):
    await env.ctx.kv.set("important_undated_weekly", True)
    await _week(env.ctx)
    await _high(env.ctx, 1)
    summary_id, _ = await run_weekly(env.ctx)
    assert "без даты" not in env.tg.messages[summary_id].text
