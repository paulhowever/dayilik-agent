"""The owner's rule: a deed without a date or deadline is never reminded about. Nothing the bot writes by
itself (morning, deadlines, evening, the week draft, the week summary) carries one; /dd, the board and direct
answers still show it.

The one exception: his «важно» deeds without a date, one line
«Важное без даты» in the Sunday summary, only while he switched important_undated_weekly on (off by default).
Ordinary and «не горит» deeds without a date stay out of everything, switch or not.

Every builder is run on a plan with both kinds of deeds: the undated one must be left out and its dated twin must be
listed, so a builder that returns nothing at all (or breaks) cannot pass for «keeps the rule»."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from planner.features.links import LinksFeature
from planner.features.proactive import ProactiveFeature
from planner.features.proactive.deadlines import build_deadlines
from planner.features.proactive.evening import build_check, build_evening
from planner.features.proactive.morning import build_morning
from planner.features.proactive.weekly import build_draft, run_weekly
from planner.models import Item, ItemStatus, ItemType
from planner.text import importance
from planner.text.dates import WEEKDAY_KEYS, plan_week_monday
from tests.fakes import make_env

MSK = ZoneInfo("Europe/Moscow")
SUN = date(2026, 10, 18)  # the day the week draft is written
UNDATED = "забытое дело без срока"
TODAYS = "дело на сегодня"
DEADLINE = "сдать отчёт"
LAB = "лаба 5 вычгем"


@pytest.fixture
async def env(db, clock):
    # No calendar: the morning then lists the plan's items themselves (with one, today's lines come from the calendar
    # and a plain insert never reaches it). Links: the lab day's morning line.
    e = await make_env(db, clock, features=[ProactiveFeature(), LinksFeature()], calendar=False)
    e.clock.set(datetime.combine(SUN, time(18), tzinfo=MSK))
    return e


def _prompt_text(prompt) -> str:
    """Header, footer and the line of every offer (the old helper read `o.label`, which an Offer does not have: it
    never met an offer, because with undated deeds only every builder answered None)."""
    return "" if prompt is None else "\n".join([prompt.header, prompt.footer, *(o.line for o in prompt.offers)])


def _at(day: date) -> datetime:
    return datetime.combine(day, time(0), tzinfo=MSK)


async def _plan(ctx, today: date) -> None:
    """The same deed in four topics without a date, and the dated ones every builder is expected to list."""
    for topic in ("summary", "itmo", "work", "it"):
        await ctx.items.insert(Item(type=ItemType.TASK, title=UNDATED, status=ItemStatus.ACTIVE, topic=topic))
    await ctx.items.insert(Item(type=ItemType.TASK, title=TODAYS, status=ItemStatus.ACTIVE, topic="summary",
                                start_at=_at(today), all_day=True))
    await ctx.items.insert(Item(type=ItemType.DEADLINE, title=DEADLINE, status=ItemStatus.ACTIVE, topic="summary",
                                start_at=_at(today + timedelta(days=1)), all_day=True))  # 1 day: a deadline offset
    await ctx.items.insert(Item(type=ItemType.TASK, title=LAB, status=ItemStatus.ACTIVE, topic="itmo",
                                start_at=_at(today + timedelta(days=3)), all_day=True))


async def _texts(ctx, today: date) -> dict[str, str]:
    return {
        "week draft": (await build_draft(ctx, plan_week_monday(today))).plain,
        "morning": str(await build_morning(ctx, today)),
        "deadlines": _prompt_text(await build_deadlines(ctx, today)),
        "evening": _prompt_text(await build_evening(ctx, today)),
        "evening check": _prompt_text(await build_check(ctx, today)),
    }


@pytest.fixture(params=[None, "the day itself"], ids=["no lab day", "today is the lab day"])
async def planned(env, request):
    """The plan seeded, and the lab_day setting either empty or today's weekday: on the lab day the morning has an
    extra «Лабы:» line of study tasks, the one place that lists deeds beyond today's plan."""
    today = env.ctx.clock.today()
    await _plan(env.ctx, today)
    if request.param:
        await env.ctx.kv.set("lab_day", WEEKDAY_KEYS[today.weekday()])
    return env


async def test_no_proactive_text_carries_an_undated_deed(planned):
    texts = await _texts(planned.ctx, planned.ctx.clock.today())
    assert {name: UNDATED in text for name, text in texts.items()} == {name: False for name in texts}


async def test_the_same_builders_do_list_a_dated_deed(planned):
    """The control: with undated deeds only, most builders return nothing and would pass the test above."""
    texts = await _texts(planned.ctx, planned.ctx.clock.today())
    assert DEADLINE in texts["week draft"] and TODAYS in texts["morning"] and DEADLINE in texts["deadlines"]
    assert TODAYS in texts["evening"] and TODAYS in texts["evening check"]


async def test_on_the_lab_day_the_morning_lists_the_dated_study_task_and_not_the_undated_one(env):
    today = env.ctx.clock.today()
    await _plan(env.ctx, today)
    await env.ctx.kv.set("lab_day", WEEKDAY_KEYS[today.weekday()])
    text = str(await build_morning(env.ctx, today))
    assert "Лабы:" in text and LAB in text  # the lab line is there and lists the dated task
    assert UNDATED not in text

    await env.ctx.kv.set("lab_day", WEEKDAY_KEYS[(today.weekday() + 1) % 7])  # another day: no lab line at all
    assert "Лабы:" not in str(await build_morning(env.ctx, today))


HIGH_UNDATED = "важное дело без срока"
LOW_UNDATED = "неспешное дело без срока"


async def _week_summary(env) -> str:
    summary_id, _ = await run_weekly(env.ctx)
    return env.tg.messages[summary_id].text


async def _levels(ctx) -> None:
    """A high and a low deed without a date, next to the ordinary ones of _plan."""
    for title, level in ((HIGH_UNDATED, importance.HIGH), (LOW_UNDATED, importance.LOW)):
        await ctx.items.insert(Item(type=ItemType.TASK, title=title, status=ItemStatus.ACTIVE, topic="summary",
                                    meta={importance.KEY: level}))


async def test_the_week_summary_carries_no_undated_deed_of_any_level_by_default(env):
    today = env.ctx.clock.today()
    await _plan(env.ctx, today)
    await _levels(env.ctx)
    assert await env.ctx.kv.get("important_undated_weekly") is False
    text = await _week_summary(env)
    assert "Итог недели" in text  # the control: the summary went out
    assert not [t for t in (UNDATED, HIGH_UNDATED, LOW_UNDATED) if t in text]


async def test_switched_on_only_his_high_undated_deed_is_in_the_one_sunday_line(env):
    today = env.ctx.clock.today()
    await _plan(env.ctx, today)
    await _levels(env.ctx)
    await env.ctx.kv.set("important_undated_weekly", True)
    text = await _week_summary(env)
    assert UNDATED not in text and LOW_UNDATED not in text
    assert [line for line in text.splitlines() if HIGH_UNDATED in line] == [f"Важное без даты: {HIGH_UNDATED}"]
    texts = await _texts(env.ctx, today)  # the switch opens the Sunday line only: every other text stays without
    assert {name: HIGH_UNDATED in t or UNDATED in t or LOW_UNDATED in t for name, t in texts.items()} == {
        name: False for name in texts}
