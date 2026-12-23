"""Proactive feature: weekly summary, next week's draft, reading back an edited draft, commands."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from aiogram.types import Chat, Message, Update, User

from planner.features.proactive import ProactiveFeature
from planner.features.proactive.weekly import WEEKLY_SYSTEM, build_draft, run_weekly
from planner.models import Item, ItemStatus, ItemType
from planner.services.dispatch import dispatch_text
from planner.text import tone
from tests.fakes import BOT_THREAD, CHAT, OWNER, live_env, make_env, make_msg, test_bot

MSK = ZoneInfo("Europe/Moscow")
SUN = date(2026, 10, 18)
MON = date(2026, 10, 19)


def at(day: date, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(day, time(hh, mm), tzinfo=MSK)


async def add(env, title, day=None, *, type=ItemType.TASK, topic="summary", hour=None, accept=True, **meta):
    start = (at(day, hour) if hour is not None else at(day, 0)) if day else None
    draft = Item(type=type, title=title, topic=topic, start_at=start, all_day=day is not None and hour is None,
                 meta=dict(meta))
    (item,) = await env.ctx.actions.propose([draft])
    return await env.ctx.actions.accept(item.id) if accept else item


@pytest.fixture
async def env(db, clock):
    env = await make_env(db, clock, features=[ProactiveFeature()])
    env.clock.set(at(SUN, 18))
    return env


async def plan_next_week(env):
    await add(env, "тренировка", MON + timedelta(days=1), type=ItemType.EVENT, topic="gym")
    await add(env, "лаба 3 вычгем", MON, type=ItemType.DEADLINE, topic="itmo")
    sobes = await add(env, "созвон", MON + timedelta(days=1), type=ItemType.EVENT, hour=15)
    await add(env, "кардио", date(2026, 10, 16), type=ItemType.EVENT, topic="gym", hour=19,
              rrule="FREQ=WEEKLY;BYDAY=FR")
    await add(env, "дз теорвер", topic="itmo")  # undated study task
    await add(env, "черновое", MON, accept=False)  # proposed items are not in the plan
    await add(env, "сегодняшнее", SUN)  # this week
    return sobes


DRAFT = (
    "ПОНЕДЕЛЬНИК\n"
    "- лаба 3 вычгем (дедлайн)\n"
    "ВТОРНИК (тренировка)\n"
    "- созвон 15:00\n"
    "СРЕДА\n"
    "ЧЕТВЕРГ\n"
    "ПЯТНИЦА (кардио 19:00)\n"
    "СУББОТА\n"
    "ВОСКРЕСЕНЬЕ"
)


async def test_draft_in_users_format(env):
    await plan_next_week(env)
    draft = await build_draft(env.ctx, MON)
    assert draft.plain == DRAFT
    linked = {e["text"]: e["items"] for e in draft.entries}
    assert set(linked) == {"тренировка", "лаба 3 вычгем (дедлайн)", "созвон 15:00", "кардио 19:00"}
    assert all(len(ids) == 1 for ids in linked.values())


async def test_undated_tasks_stay_out_of_the_week_draft_even_with_a_lab_day(env):
    await plan_next_week(env)
    await env.ctx.kv.set("lab_day", "tue")
    draft = await build_draft(env.ctx, MON)
    assert "теорвер" not in draft.plain


@pytest.mark.nonprod(evening_check=False, plan_source="pin")
async def test_weekly_summary_and_draft_messages(env):
    await plan_next_week(env)
    env.clock.set(at(date(2026, 10, 13), 12))  # Tuesday of this week
    done1 = await add(env, "сдать справку", date(2026, 10, 13))
    done2 = await add(env, "паспорт скан", date(2026, 10, 13), topic="docs")
    moved = await add(env, "позвонить", date(2026, 10, 13))
    dropped = await add(env, "лишнее", date(2026, 10, 14))
    for item in (done1, done2):
        await env.ctx.actions.done(item.id)
    await env.ctx.actions.postpone(moved.id, 1)
    await env.ctx.actions.drop(dropped.id)
    await env.ctx.db.execute("INSERT INTO day_scores (day, score, ts) VALUES ('2026-10-13', 3, 'x'), "
                             "('2026-10-14', 4, 'x')")
    env.clock.set(at(SUN, 18))
    env.llm.responses["weekly_review"] = lambda content: {"text": "Неделя <ровная>: 2 закрыто."}

    summary_id, draft_id = await run_weekly(env.ctx)
    summary = env.tg.messages[summary_id]
    assert summary.thread_id == 10 and env.tg.messages[draft_id].thread_id == 10
    assert summary.text.splitlines()[:5] == [
        "📊 <b>Итог недели, 12–18 окт</b>",
        "Сделано: 2 · перенесено: 1 · снято: 1",
        "Не закрыто из плана недели: 2",  # «позвонить» (moved to Wed) and today's item
        "Средняя оценка дня: 3.5",
        "",
    ]
    assert "Неделя &lt;ровная&gt;: 2 закрыто." in summary.text
    assert "Ниже 19–25 окт так, как её видит бот" in summary.text
    assert env.tg.messages[draft_id].text == DRAFT  # plain text, nothing to escape here

    task, data_class, content = env.llm.calls[-1]
    assert (task, data_class) == ("weekly_review", "text")
    assert "сдать справку" in content and "позвонить" in content
    assert "паспорт" not in content  # docs never reaches an LLM
    assert await env.ctx.notifier.sent_today() == 2


@pytest.mark.nonprod(plan_source="pin")
async def test_weekly_falls_back_to_numbers_without_llm(env):
    await plan_next_week(env)
    summary_id, _ = await run_weekly(env.ctx)  # ScriptedLLM has no weekly_review answer -> LLMError
    text = env.tg.messages[summary_id].text
    assert text.startswith("📊 <b>Итог недели, 12–18 окт</b>\nСделано: 0")
    assert "так, как её видит бот" in text


async def test_quiet_week_sends_nothing(env):
    assert await run_weekly(env.ctx) == (None, None)
    assert env.tg.sent == [] and env.llm.calls == []


@pytest.mark.nonprod(plan_source="pin")
async def test_reply_to_other_message_goes_to_core(env):
    await dispatch_text(env.ctx, make_msg("ВТОРНИК\n- купить скотч", msg_id=79, reply_to=5, date=at(SUN, 19)))
    (item,) = await env.ctx.items.by_source(CHAT, 79)
    assert item.start_at.date() == MON + timedelta(days=1)


# --- commands through the dispatcher ----------------------------------------------------------------

def forum_command(text, msg_id, thread_id=40):
    forum = Chat(id=CHAT, type="supergroup", is_forum=True, title="планер")
    return Message(message_id=msg_id, date=datetime(2026, 10, 18, 15, 0, tzinfo=UTC), chat=forum,
                   from_user=User(id=OWNER, is_bot=False, first_name="P"), text=text,
                   message_thread_id=thread_id, is_topic_message=True)


@pytest.mark.nonprod(plan_source="pin")
async def test_commands_reply_in_place(env):
    from aiogram import Dispatcher

    await add(env, "дз", SUN)
    dp = Dispatcher()
    dp["ctx"] = env.ctx
    dp.include_router(ProactiveFeature().router())
    bot = test_bot()

    await dp.feed_update(bot, Update(update_id=1, message=forum_command("/today", 501)))
    assert env.tg.sent[-1].reply_to == 501 and env.tg.sent[-1].thread_id == 40
    assert "План на вс, 18 окт" in env.tg.sent[-1].text
    await dp.feed_update(bot, Update(update_id=2, message=forum_command("/review", 502)))
    assert env.tg.sent[-1].reply_to == 502 and "p:done:" in env.tg.sent[-1].buttons()[0]
    assert await env.ctx.notifier.sent_today() == 0  # replies to commands are not counted
    await bot.session.close()


@pytest.mark.parametrize("command", ["/week", "/неделя"])
async def test_the_owners_week_shows_seven_days_by_code_in_the_forum(db, clock, command):
    env = await live_env(db, clock, features=[ProactiveFeature()])
    try:
        env.clock.set(at(SUN, 18))
        await add(env, "сдать справку", SUN)
        await add(env, "тренировка", SUN + timedelta(days=6), type=ItemType.EVENT, hour=15)
        await add(env, "позвонить", SUN + timedelta(days=7))
        env.llm.responses["weekly_review"] = lambda content: {"text": "Итог от модели."}

        await env.dp.feed_update(env.bot, Update(update_id=1, message=forum_command(command, 501, BOT_THREAD)))

        (reply,) = env.session.sends()
        assert reply.chat_id == CHAT and reply.message_thread_id == BOT_THREAD
        assert reply.reply_parameters.message_id == 501
        assert reply.text == "🗓 <b>Сегодня</b> · вс, 18 окт\n• сдать справку\n\n🗓 <b>сб, 24 окт</b>\n• 15:00 тренировка"
        assert env.llm.calls == []
        assert await env.ctx.notifier.sent_today() == 0
    finally:
        await env.bot.session.close()


async def test_reopened_item_counts_as_open_not_done(env):
    from planner.features.proactive.weekly import week_stats

    item = await add(env, "позвонить", SUN)
    await env.ctx.actions.done(item.id)
    await env.ctx.actions.update(item.id, action="reopen", status=ItemStatus.ACTIVE)
    dropped = await add(env, "снятое", SUN)
    await env.ctx.actions.drop(dropped.id)
    await env.ctx.actions.update(dropped.id, action="reopen", status=ItemStatus.ACTIVE)
    stats = await week_stats(env.ctx, SUN)
    assert stats.done == [] and stats.dropped == []
    assert {i.id for i in stats.open} == {item.id, dropped.id}


async def test_matches_are_not_the_plan_in_the_weekly_summary(env):
    from planner.features.proactive.weekly import week_stats

    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="⚽ Арсенал — Спартак (РПЛ)", status=ItemStatus.ACTIVE,
                                    topic="sport", start_at=at(SUN, 19)))
    await env.ctx.items.insert(Item(type=ItemType.EVENT, title="⚽ Севилья — Интер (ЛЧ)", status=ItemStatus.ACTIVE,
                                    topic="sport", start_at=at(MON, 22)))
    stats = await week_stats(env.ctx, SUN)
    assert stats.open == []
    draft = await build_draft(env.ctx, MON)
    assert draft.empty


async def test_undone_and_unstruck_lines_leave_no_facts(env):
    from datetime import datetime as dt

    from planner.features.proactive.weekly import week_stats

    item = await add(env, "позвонить", SUN)
    await env.ctx.actions.done(item.id)
    await env.ctx.actions.undo()
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM plan_events") == 0

    edited = dt(2026, 10, 18, 18, 30, tzinfo=MSK)
    await env.ctx.intake.handle_message(make_msg("купить воду\nпозвонить маме", 70, date=at(SUN, 17)))
    await env.ctx.intake.handle_edit(make_msg("купить воду\nпозвонить маме", 70, date=at(SUN, 17), edited=edited,
                                              struck=[(0, len("купить воду"))]))
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM plan_events WHERE kind = 'day_closed'") == 1
    await env.ctx.intake.handle_edit(make_msg("купить воду\nпозвонить маме", 70, date=at(SUN, 17),
                                              edited=edited + timedelta(minutes=5)))
    assert await env.ctx.db.fetchval("SELECT COUNT(*) FROM plan_events WHERE kind = 'day_closed'") == 0
    assert (await week_stats(env.ctx, SUN)).done == []


async def test_the_week_comment_takes_his_tone(env):
    """The model's comment gets his tone's paragraph last; «спокойный» leaves the prompt as it was."""
    env.clock.set(at(date(2026, 10, 13), 12))
    await env.ctx.actions.done((await add(env, "сдать справку", date(2026, 10, 13))).id)
    env.clock.set(at(SUN, 18))
    env.llm.responses["weekly_review"] = lambda content: {"text": "Итог."}
    await env.ctx.kv.set("tone", tone.BOLD)
    await run_weekly(env.ctx)
    system = next(r.system for r in reversed(env.llm.requests) if r.task == "weekly_review")
    assert system.endswith(tone.prompt_part(tone.BOLD)) and system.startswith(WEEKLY_SYSTEM)
