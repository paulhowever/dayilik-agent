"""Close flow from «бот»: «закрой» closes, «сделал» walks the stages, short subjects name
an item, a soft/hard deadline pair closes together."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType, Stage
from planner.services import chat_actions
from planner.services.chat_actions.move import moved_news
from tests import test_capture
from tests.test_asks_phase3 import _item

env = test_capture.env


async def _press(env, kind: str, arg: str) -> str:
    action_id = await env.ctx.db.execute("INSERT INTO chat_actions (kind, arg, created_at) VALUES (?, ?, '')",
                                         (kind, arg))
    return await chat_actions.resolve(env.ctx, action_id, True)


# «закрой» closes at once; only «сделал / задефал» walks the stages
async def test_close_word_closes_a_staged_item_at_once(env):
    item = await _item(env, "ос дз контейнеры", day=28, type=ItemType.DEADLINE, topic="itmo", stage=Stage.DO.value)
    prep = await chat_actions.prepare(env.ctx, chat_actions.Proposed("done", "ос дз контейнеры"),
                                      "закрой ос дз контейнеры")
    assert prep.closing is not None and prep.closing.startswith("<b>Закрыть?</b>"), prep.closing
    await _press(env, prep.proposed.kind, prep.proposed.arg)
    assert (await env.ctx.items.get(item.id)).status == ItemStatus.DONE


async def test_made_word_still_walks_the_stage(env):
    item = await _item(env, "ос дз контейнеры", day=28, type=ItemType.DEADLINE, topic="itmo", stage=Stage.DO.value)
    prep = await chat_actions.prepare(env.ctx, chat_actions.Proposed("done", "ос дз контейнеры"),
                                      "сделал ос дз контейнеры")
    assert prep.closing.startswith("<b>Отметить стадию?</b>"), prep.closing
    await _press(env, prep.proposed.kind, prep.proposed.arg)
    saved = await env.ctx.items.get(item.id)
    assert saved.status == ItemStatus.ACTIVE and saved.stage != Stage.DO.value


# a two-letter subject («тв», «ос») names the item; «дз» alone names nothing
async def test_short_subject_names_the_item(env):
    item = await _item(env, "дз по тв комбинаторика, мягкий дд", day=25, type=ItemType.DEADLINE, topic="itmo")
    assert [i.id for i in await chat_actions.items_matched(env.ctx, "дз по тв")] == [item.id]


async def test_a_lab_by_a_two_letter_subject_finds_its_homework(env):
    item = await _item(env, "ос дз контейнеры", day=28, type=ItemType.DEADLINE, topic="itmo")
    assert [i.id for i in await chat_actions.items_matched(env.ctx, "лаба по ос")] == [item.id]


async def test_filler_words_alone_name_nothing(env):
    await _item(env, "дз по тв комбинаторика, мягкий дд", day=25, type=ItemType.DEADLINE, topic="itmo")
    assert await chat_actions.items_matched(env.ctx, "дз") == []


# closing one deadline of a soft/hard pair closes its twin (same task, same subject)
async def _study(env, title, day):
    item = await _item(env, title, day=day, type=ItemType.DEADLINE, topic="itmo")
    return await env.ctx.items.update(item.copy(subject="тв"))


async def test_closing_the_soft_deadline_closes_the_hard_one(env):
    soft = await _study(env, "дз по тв комбинаторика, мягкий дд", 25)
    hard = await _study(env, "дз по тв комбинаторика, хард дд", 29)
    other = await _study(env, "дз по тв other, хард дд", 29)
    prep = await chat_actions.prepare(env.ctx, chat_actions.Proposed("done", "дз по тв комбинаторика, мягкий дд"),
                                      "закрой дз по тв комбинаторика, мягкий дд")
    assert "хард дд" in prep.closing, prep.closing
    await _press(env, prep.proposed.kind, prep.proposed.arg)
    assert [(await env.ctx.items.get(i.id)).status for i in (soft, hard, other)] == [
        ItemStatus.DONE, ItemStatus.DONE, ItemStatus.ACTIVE]


# the twin lives in the same topic
async def test_a_deadline_of_another_topic_is_no_twin(env):
    soft = await _item(env, "отчёт, мягкий дд", day=25, type=ItemType.DEADLINE, topic="itmo")
    other = await _item(env, "отчёт, хард дд", day=29, type=ItemType.DEADLINE, topic="work")
    prep = await chat_actions.prepare(env.ctx, chat_actions.Proposed("done", "отчёт мягкий"), "закрой отчёт мягкий")
    assert prep.proposed.arg.startswith(str(soft.id)), prep.proposed
    await _press(env, prep.proposed.kind, prep.proposed.arg)
    assert (await env.ctx.items.get(other.id)).status == ItemStatus.ACTIVE
# every path that closes an item (evening «Сделано», a photo's answer) closes the twin too
async def test_actions_done_closes_the_twin_in_the_same_undo_group(env):
    soft = await _study(env, "дз по тв комбинаторика, мягкий дд", 25)
    hard = await _study(env, "дз по тв комбинаторика, хард дд", 29)
    await env.ctx.actions.done(soft.id)
    assert (await env.ctx.items.get(hard.id)).status == ItemStatus.DONE
    await env.ctx.actions.undo()
    assert [(await env.ctx.items.get(i.id)).status for i in (soft, hard)] == [ItemStatus.ACTIVE] * 2


# «лабу» is no part of the score, but it tells a lab from a homework of the same subject
async def test_lab_word_picks_the_lab_over_a_nearer_homework(env):
    await _item(env, "дз по стате", day=20, type=ItemType.DEADLINE, topic="itmo")
    lab = await _item(env, "лаба по стате", day=28, type=ItemType.DEADLINE, topic="itmo")
    assert (await chat_actions.items_matched(env.ctx, "лабу по стате"))[0].id == lab.id


# «сделал» + three plan lines → one «Закрыть?» with all three, one «Да» closes them all
async def test_done_with_three_lines_proposes_all_three(env):
    a = await _item(env, "дз по тв комбинаторика, мягкий дд", day=25, type=ItemType.DEADLINE, topic="itmo")
    b = await _item(env, "ос дз контейнеры", day=28, type=ItemType.DEADLINE, topic="itmo")
    c = await _item(env, "дз5 по музею", day=30, type=ItemType.DEADLINE, topic="itmo")
    question = ("сделал\n• дз по тв комбинаторика, мягкий дд · до вс, 25 окт\n• ос дз контейнеры · до ср, 28 окт\n"
                "• дз5 по музею · до пт, 30 окт")
    prep = await chat_actions.prepare(env.ctx, chat_actions.Proposed("done", "дз по тв комбинаторика"), question)
    assert all(t in prep.closing for t in ("комбинаторика", "контейнеры", "музею")), prep.closing
    await _press(env, prep.proposed.kind, prep.proposed.arg)
    assert [(await env.ctx.items.get(i.id)).status for i in (a, b, c)] == [ItemStatus.DONE] * 3


async def test_the_model_names_several_deeds_with_semicolons(env):
    a = await _item(env, "дз по тв комбинаторика", day=25, type=ItemType.DEADLINE, topic="itmo")
    b = await _item(env, "ос дз контейнеры", day=28, type=ItemType.DEADLINE, topic="itmo")
    c = await _item(env, "дз5 по музею", day=30, type=ItemType.DEADLINE, topic="itmo")
    other = await _item(env, "отчёт по стате", day=29, type=ItemType.DEADLINE, topic="itmo")
    assert "через «;»" in chat_actions.prompt_part() and "через «;»" in chat_actions.prompt_part(own=False)
    proposed = chat_actions.normalize("done", "дз по тв; ос контейнеры; дз5 музей")
    prep = await chat_actions.prepare(env.ctx, proposed, "я сделал лабу по тв, музей и физру")
    assert prep.closing.startswith("<b>Закрыть?</b>") and prep.closing.count("\n") == 3, prep.closing
    await _press(env, prep.proposed.kind, prep.proposed.arg)
    assert [(await env.ctx.items.get(i.id)).status for i in (a, b, c, other)] == [ItemStatus.DONE] * 3 + [
        ItemStatus.ACTIVE]


async def test_one_undo_reopens_every_deed_one_yes_closed(env):
    a = await _study(env, "дз по тв комбинаторика, мягкий дд", 25)
    hard = await _study(env, "дз по тв комбинаторика, хард дд", 29)
    b = await _item(env, "ос дз контейнеры", day=28, type=ItemType.DEADLINE, topic="itmo")
    prep = await chat_actions.prepare(env.ctx, chat_actions.Proposed("done", "тв комбинаторика мягкий; ос контейнеры"),
                                      "закрой тв и физру")
    await _press(env, prep.proposed.kind, prep.proposed.arg)
    assert [(await env.ctx.items.get(i.id)).status for i in (a, hard, b)] == [ItemStatus.DONE] * 3
    await env.ctx.actions.undo()
    assert [(await env.ctx.items.get(i.id)).status for i in (a, hard, b)] == [ItemStatus.ACTIVE] * 3


# the reply after «Да» counts stage steps and a twin closed by its pair, never «закрыл 0 из 2»
async def test_the_reply_counts_stage_steps(env):
    await _item(env, "ос дз контейнеры", day=28, type=ItemType.DEADLINE, topic="itmo", stage=Stage.DO.value)
    await _item(env, "дз5 по музею", day=30, type=ItemType.DEADLINE, topic="itmo", stage=Stage.DO.value)
    prep = await chat_actions.prepare(env.ctx, chat_actions.Proposed("done", "ос контейнеры; музей"),
                                      "сделал физру и музей")
    said = await _press(env, prep.proposed.kind, prep.proposed.arg)
    assert "закрыл" not in said and "2" in said, said


async def test_a_twin_closed_by_its_pair_is_no_miss(env):
    soft = await _study(env, "дз по тв комбинаторика, мягкий дд", 25)
    hard = await _study(env, "дз по тв комбинаторика, хард дд", 29)
    said = await _press(env, "done", f"{soft.id},{hard.id}:close")
    assert said == "✅ <i>закрыл все</i>", said


# a pasted plan line with a close word closes by code when the model offered nothing (its snapshot: 14 days)
async def _pasted_env(env):
    kept = await _item(env, "Hard deadline 15 нояб. 2026 г.,", day=29, type=ItemType.DEADLINE, topic="itmo")
    others = [
        await _item(env, "дз по тв: графы, дд нет", type=ItemType.DEADLINE, topic="itmo"),
        await _item(env, "дз по тв комбинаторика, хард дд", day=22, type=ItemType.DEADLINE, topic="itmo"),
        await _item(env, "новый дд по тв; Soft deadline 8 нояб. 2026 г.,", day=22, type=ItemType.DEADLINE,
                    topic="itmo"),
    ]
    return kept, others


async def test_a_pasted_plan_line_with_a_close_word_closes_without_the_model(env):
    kept, others = await _pasted_env(env)
    line = "• Hard deadline 15 нояб. 2026 г., · до вс, 15 нояб, 23:59 - закрой"
    prep = await chat_actions.prepare(env.ctx, None, line)
    assert prep.proposed is not None and prep.closing and "Hard deadline 15 нояб" in prep.closing
    await _press(env, prep.proposed.kind, prep.proposed.arg)
    assert (await env.ctx.items.get(kept.id)).status == ItemStatus.DONE
    assert [(await env.ctx.items.get(i.id)).status for i in others] == [ItemStatus.ACTIVE] * 3


async def test_a_pasted_plan_line_without_a_close_word_is_left_alone(env):
    await _pasted_env(env)
    prep = await chat_actions.prepare(env.ctx, None, "• Hard deadline 15 нояб. 2026 г., · до вс, 15 нояб, 23:59")
    assert prep == chat_actions.Prepared(None, None, None, [])


async def test_a_close_word_without_a_plan_line_or_a_known_one_is_left_alone(env):
    await _pasted_env(env)
    assert (await chat_actions.prepare(env.ctx, None, "закрой дедлайн по тв")).proposed is None
    prep = await chat_actions.prepare(env.ctx, None, "• Чего нет в плане · до вс, 15 нояб - закрой")
    assert prep == chat_actions.Prepared(None, None, None, [])


# the day of a pasted plan line picks among items of one name
MSK = ZoneInfo("Europe/Moscow")
TITLE = "занести отчёт в деканат"


async def _nov(env, title=TITLE, day=25, *, type=ItemType.TASK, end=None):
    return await env.ctx.items.insert(Item(
        type=type, title=title, status=ItemStatus.ACTIVE, topic="summary", all_day=True,
        start_at=datetime(2026, 11, day, tzinfo=MSK), end_at=datetime(2026, 11, end, tzinfo=MSK) if end else None))


def _now(env, hour):
    env.ctx.clock.set(datetime(2026, 11, 25, hour, 4))


def _ids(prep) -> set[int]:
    return {int(x) for x in prep.proposed.arg.partition(":")[0].split(",")}


async def _asked(env, question, words=TITLE):
    proposed = None if words is None else chat_actions.Proposed("done", words)
    return await chat_actions.prepare(env.ctx, proposed, question)


@pytest.mark.parametrize("hour", [9, 11, 13, 21])
@pytest.mark.parametrize("sep", [" ", "\n"])
async def test_the_day_of_the_pasted_line_picks_the_item(env, hour, sep):
    _now(env, hour)
    today, tomorrow = await _nov(env, day=25), await _nov(env, day=26)
    for item, line in ((today, f"• {TITLE} · ср, 25 нояб"), (tomorrow, f"• {TITLE} · чт, 26 нояб")):
        prep = await _asked(env, f"закрой{sep}{line}")
        assert _ids(prep) == {item.id}, prep.closing
        assert prep.closing.startswith("<b>Закрыть?</b>"), prep.closing


async def test_a_one_line_close_works_without_the_model(env):
    _now(env, 21)
    today = await _nov(env, day=25)
    await _nov(env, day=26)
    prep = await _asked(env, f"закрой • {TITLE} · ср, 25 нояб", words=None)
    assert prep.proposed is not None and _ids(prep) == {today.id}, prep


@pytest.mark.parametrize(("said", "day"), [("ср, 26 нояб", 26), ("до пт, 25 нояб", 25), ("26.11", 26),
                                           ("чт, 26 нояб 2026, 15:00", 26)])
async def test_the_date_wins_over_the_weekday(env, said, day):
    _now(env, 9 if day == 26 else 21)
    items = {d: await _nov(env, day=d, type=ItemType.DEADLINE) for d in (25, 26)}
    prep = await _asked(env, f"закрой • {TITLE} · {said}")
    assert _ids(prep) == {items[day].id}, prep.closing


async def test_no_open_item_on_the_named_day_is_said_and_the_other_one_offered(env):
    _now(env, 21)
    other = await _nov(env, day=26)
    prep = await _asked(env, f"закрой • {TITLE} · ср, 25 нояб")
    assert prep.closing.startswith("<i>На ср, 25 нояб открытого «"), prep.closing
    assert "<b>Закрыть?</b>" in prep.closing and "26.11" in prep.closing, prep.closing
    assert _ids(prep) == {other.id}
    assert (await env.ctx.items.get(other.id)).status == ItemStatus.ACTIVE  # still waits for «Да»


async def test_a_missed_day_never_takes_the_item_another_line_names(env):
    _now(env, 21)
    only = await _nov(env, day=26)
    prep = await _asked(env, f"закрой\n• {TITLE} · ср, 25 нояб\n• {TITLE} · чт, 26 нояб")
    assert _ids(prep) == {only.id}, prep.closing
    assert "На ср, 25 нояб открытого" in prep.closing, prep.closing


async def test_several_pasted_lines_take_each_its_own_day(env):
    _now(env, 21)
    a, b = await _nov(env, day=25), await _nov(env, day=26)
    await _nov(env, day=27)
    other = await _nov(env, "купить воду", day=27)
    question = f"закрой\n• {TITLE} · чт, 26 нояб\n• {TITLE} · ср, 25 нояб\n• купить воду · пт, 27 нояб"
    prep = await _asked(env, question, words=f"{TITLE}; купить воду")
    assert _ids(prep) == {a.id, b.id, other.id}, prep.closing
    assert "открытого" not in prep.closing, prep.closing


async def test_the_models_other_words_stay_next_to_a_pasted_line(env):
    _now(env, 21)
    await _nov(env, day=25)
    named = await _nov(env, day=26)
    other = await _nov(env, "купить воду", day=27)
    prep = await _asked(env, f"купил воду и закрой\n• {TITLE} · чт, 26 нояб", words=f"{TITLE}; купить воду")
    assert _ids(prep) == {named.id, other.id}, prep.closing


async def test_a_soft_hard_pair_with_pasted_days(env):
    _now(env, 21)
    soft = await _study(env, "дз по тв комбинаторика, мягкий дд", 25)
    hard = await _study(env, "дз по тв комбинаторика, хард дд", 29)
    prep = await _asked(env, "закрой • дз по тв комбинаторика, мягкий дд · до вс, 25 окт",
                        words="дз по тв комбинаторика, мягкий дд")
    assert _ids(prep) == {soft.id} and "хард дд" in prep.closing, prep.closing
    await _press(env, prep.proposed.kind, prep.proposed.arg)
    assert (await env.ctx.items.get(hard.id)).status == ItemStatus.DONE


# no day said: by local days, overdue first, then today (an all-day item of today is not «farther» at 21:00)
async def test_without_a_day_todays_all_day_item_beats_tomorrows_in_the_evening(env):
    _now(env, 21)
    await _nov(env, day=26)
    today = await _nov(env, day=25)
    assert [i.id for i in await chat_actions.items_matched(env.ctx, TITLE)][0] == today.id


async def test_without_a_day_overdue_goes_first(env):
    _now(env, 21)
    today, tomorrow = await _nov(env, day=25), await _nov(env, day=26)
    overdue = await _nov(env, day=20, type=ItemType.DEADLINE)
    assert [i.id for i in await chat_actions.items_matched(env.ctx, TITLE)] == [overdue.id, today.id, tomorrow.id]


async def test_a_past_event_is_no_overdue_and_a_running_one_is_todays(env):
    _now(env, 13)
    past = await _nov(env, day=24, type=ItemType.EVENT)
    running = await _nov(env, day=20, type=ItemType.EVENT, end=27)
    tomorrow = await _nov(env, day=26)
    assert [i.id for i in await chat_actions.items_matched(env.ctx, TITLE)] == [running.id, tomorrow.id, past.id]


# the summary's overdue and «Позже» lines begin with the day
async def test_a_line_that_begins_with_its_day(env):
    _now(env, 21)
    overdue = await _nov(env, day=20)
    later = await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title=TITLE, status=ItemStatus.ACTIVE,
                                            topic="summary", start_at=datetime(2026, 12, 18, 18, 30, tzinfo=MSK)))
    for item, line in ((overdue, f"• ⚠️ пт, 20 нояб · {TITLE}"), (later, f"• пт, 18 дек, 18:30 · ⏳ {TITLE}"),
                       (later, f"• пт, 18 дек · {TITLE}")):
        for words in (TITLE, None):
            for question in (f"закрой {line}", f"закрой\n{line}", f"{line} - закрой"):
                prep = await _asked(env, question, words=words)
                assert prep.proposed == chat_actions.Proposed("done", f"{item.id}:close"), (question, prep)
                assert prep.closing.startswith("<b>Закрыть?</b>"), prep.closing


# an overdue line copied without its «•», with a quote mark stuck to it, is still read as a plan line and not
# answered with «сам план не меняю»
@pytest.mark.parametrize("question", [
    "⚠️ вс, 8 нояб · дд» - закрой", "«⚠️ вс, 8 нояб · дд» - закрой", "закрой «⚠️ вс, 8 нояб · дд»",
    "вс, 8 нояб · дд - закрой", "закрой ⚠️ вс, 8 нояб · дд"])
async def test_an_overdue_line_copied_without_its_bullet_closes(env, question):
    _now(env, 21)
    item = await _nov(env, "дд", day=22)
    await _nov(env, "дневник по практике", day=26)
    for words in ("дд", None):
        prep = await _asked(env, question, words=words)
        assert prep.proposed == chat_actions.Proposed("done", f"{item.id}:close"), (question, prep)


async def test_a_title_that_looks_like_a_day_is_a_title(env):
    _now(env, 21)
    item = await _nov(env, "8 марта", day=25)
    await _nov(env, "ср, обед", day=26)
    prep = await _asked(env, "закрой • 8 марта · ср, 25 нояб", words=None)
    assert prep.proposed is not None and _ids(prep) == {item.id}, prep


# the very title beats a similar one, whatever day each is on
async def test_the_very_title_beats_a_similar_one_on_the_named_day(env):
    _now(env, 12)
    same = await _nov(env, "отчёт по практике", day=26)
    await _nov(env, "отчёт по практикуму", day=25)
    for words in ("отчёт по практике", None):
        prep = await _asked(env, "закрой • отчёт по практике · ср, 25 нояб", words=words)
        assert _ids(prep) == {same.id}, prep.closing
        assert prep.closing.startswith("<i>На ср, 25 нояб открытого «отчёт по практике» нет"), prep.closing


# the subject before the title («истмузные: ЛР4») is part of what the line names
async def _lab(env, subject, day, title="ЛР4"):
    item = await _nov(env, title, day=day, type=ItemType.DEADLINE)
    return await env.ctx.items.update(item.copy(subject=subject, topic="itmo"))


async def test_a_line_of_another_subject_is_never_offered(env):
    _now(env, 12)
    stat = await _lab(env, "статистика", 26)
    for words in ("ЛР4 истмузные", "ЛР4", None):
        prep = await _asked(env, "закрой • истмузные: ЛР4 · до сб, 28 нояб", words=words)
        assert prep.proposed is None, prep.closing
    prep = await _asked(env, "закрой ЛР4 по статистике и\n• истмузные: ЛР4 · до сб, 28 нояб",
                        words="ЛР4 статистика; ЛР4")
    assert prep.proposed is not None and _ids(prep) == {stat.id}  # named apart from the line: it stays


async def test_the_subject_of_the_line_picks_among_one_title(env):
    _now(env, 12)
    stat, data = await _lab(env, "статистика", 28), await _lab(env, "истмузные", 28)
    for item, name in ((stat, "статистика"), (data, "истмузные")):
        prep = await _asked(env, f"закрой • {name}: ЛР4 · до сб, 28 нояб", words="ЛР4")
        assert _ids(prep) == {item.id}, prep.closing
    moved = await env.ctx.items.update(data.copy(start_at=datetime(2026, 11, 29, tzinfo=MSK)))
    prep = await _asked(env, "закрой • истмузные: ЛР4 · до сб, 28 нояб", words="ЛР4")
    assert _ids(prep) == {moved.id} and "На сб, 28 нояб открытого" in prep.closing, prep.closing


async def test_a_short_of_the_subject_is_that_subject(env):
    _now(env, 12)
    await env.ctx.glossary.upsert_source({"истмуз": "История музыки"})
    data = await _lab(env, "История музыки", 28)
    await _lab(env, "Статистика", 28)
    prep = await _asked(env, "закрой • истмуз: ЛР4 · до сб, 28 нояб", words="ЛР4")
    assert _ids(prep) == {data.id}, prep.closing


# a deed the model names apart from a pasted line is never lost
async def test_a_deed_named_next_to_a_line_of_another_number_stays(env):
    _now(env, 12)
    one = await _nov(env, "лаба 1 по стате", day=26, type=ItemType.DEADLINE)
    two = await _nov(env, "лаба 2 по стате", day=28, type=ItemType.DEADLINE)
    for words in ("лаба 1 по стате; лаба 2 по стате", "лаба 1 по стате"):
        prep = await _asked(env, "сдал лабу 1 по стате, и закрой\n• лаба 2 по стате · до сб, 28 нояб", words=words)
        assert _ids(prep) == {one.id, two.id}, prep.closing
    for words in ("лаба 2 по стате", "лаба 2 стат"):  # the line's own deed in the model's words
        prep = await _asked(env, "закрой\n• лаба 2 по стате · до сб, 28 нояб", words=words)
        assert _ids(prep) == {two.id}, prep.closing
    # not the line's title: resolved as without a line and shown on the card
    prep = await _asked(env, "закрой\n• лаба 2 по стате · до сб, 28 нояб", words="лаба по стате")
    assert _ids(prep) == {one.id, two.id}, prep.closing


async def test_a_deed_of_another_subject_next_to_a_line_stays(env):
    _now(env, 12)
    stat, data = await _lab(env, "статистика", 26), await _lab(env, "истмуз", 28)
    prep = await _asked(env, "закрой ЛР4 по стате и\n• истмуз: ЛР4 · до сб, 28 нояб",
                        words="ЛР4 статистика; ЛР4 истмуз")
    assert _ids(prep) == {stat.id, data.id}, prep.closing


async def test_the_lines_deed_in_the_models_words_is_not_doubled(env):
    _now(env, 21)
    await _nov(env, day=25)
    named = await _nov(env, day=26)
    for words in ("отчёт", "сдать отчет деканат", TITLE, f"{TITLE} 26.11", f"{TITLE} · чт, 26 нояб",
                  f"{TITLE} до чт 26 ноября"):
        prep = await _asked(env, f"закрой • {TITLE} · чт, 26 нояб", words=words)
        assert _ids(prep) == {named.id}, prep.closing


# the close word is his own, outside the title and not negated
@pytest.mark.parametrize("question", [
    "до скольки • закрыть долг по матану · ср, 25 нояб?",
    "• закрыть долг по матану · ср, 25 нояб\nдо скольки?",
    "напомни завтра в 10 про • закрыть долг по матану · ср, 25 нояб",
    "не закрывай • закрыть долг по матану · ср, 25 нояб",
    "пока не надо закрывать\n• закрыть долг по матану · ср, 25 нояб",
    "• пт, 18 дек · закрыть долг по матану",
])
async def test_a_question_or_a_no_about_a_pasted_line_is_no_close(env, question):
    _now(env, 12)
    await _nov(env, "закрыть долг по матану", day=25)
    assert await _asked(env, question, words=None) == chat_actions.Prepared(None, None, None, [])


async def test_a_no_next_to_a_pasted_line_keeps_that_line_out(env):
    _now(env, 12)
    a, b = await _nov(env, "купить воду", day=25), await _nov(env, "занести отчёт", day=25)
    question = "закрой • купить воду · ср, 25 нояб\nа это не закрывай • занести отчёт · ср, 25 нояб"
    assert _ids(await _asked(env, question, words=None)) == {a.id}, b.id


async def test_a_close_word_of_the_title_still_walks_the_stage(env):
    _now(env, 12)
    item = await _nov(env, "закрыть лабу", day=25, type=ItemType.DEADLINE)
    await env.ctx.items.update(item.copy(stage=Stage.DO.value, topic="itmo"))
    prep = await _asked(env, "сделал • закрыть лабу · до ср, 25 нояб", words="закрыть лабу")
    assert prep.closing.startswith("<b>Отметить стадию?</b>") and ":close" not in prep.proposed.arg, prep.closing


# two items of one name and day differ by their time
async def _at(env, hour, day=26, title="консультация по стате"):
    return await env.ctx.items.insert(Item(type=ItemType.EVENT, title=title, status=ItemStatus.ACTIVE, topic="itmo",
                                           start_at=datetime(2026, 11, day, hour, tzinfo=MSK)))


async def test_the_time_of_the_line_picks_within_the_day(env):
    _now(env, 12)
    a, b = await _at(env, 10), await _at(env, 18)
    line = "• консультация по стате · чт, 26 нояб, {}:00"
    for item, hour in ((a, 10), (b, 18)):
        prep = await _asked(env, f"закрой {line.format(hour)}", words="консультация по стате")
        assert _ids(prep) == {item.id}, prep.closing
        prep = await _asked(env, f"закрой • чт, 26 нояб, {hour}:00 · консультация по стате", words=None)
        assert _ids(prep) == {item.id}, prep.closing
    prep = await _asked(env, f"закрой\n{line.format(10)}\n{line.format(18)}", words="консультация по стате")
    assert _ids(prep) == {a.id, b.id}, prep.closing


async def test_two_lines_of_one_day_never_take_one_item(env):
    _now(env, 12)
    a, b = await _at(env, 10), await _at(env, 18)
    line = "• консультация по стате · чт, 26 нояб"
    assert _ids(await _asked(env, f"закрой\n{line}\n{line}", words=None)) == {a.id, b.id}


async def test_no_item_at_the_named_time_is_said(env):
    _now(env, 12)
    b = await _at(env, 18)
    prep = await _asked(env, "закрой • консультация по стате · чт, 26 нояб, 10:00", words=None)
    assert _ids(prep) == {b.id} and prep.closing.startswith("<i>На чт, 26 нояб, 10:00 открытого «"), prep.closing
    prep = await _asked(env, "закрой • консультация по стате · чт, 26 нояб, 10:00", words="консультация по стате")
    assert _ids(prep) == {b.id}


async def test_one_line_pasted_twice_is_one_item(env):
    _now(env, 12)
    only = await _at(env, 10)
    line = "• консультация по стате · чт, 26 нояб, 10:00"
    prep = await _asked(env, f"закрой\n{line}\n{line}", words=None)
    assert _ids(prep) == {only.id} and prep.closing.startswith("<b>Закрыть?</b>"), prep.closing


# «overdue first» is for what he closes; «🔁 это …» offers the nearest deed, as before
async def test_the_same_deed_button_takes_the_nearest_not_the_overdue(env):
    _now(env, 12)
    old = await env.ctx.items.insert(Item(type=ItemType.TASK, title="стирка", status=ItemStatus.ACTIVE, all_day=True,
                                          topic="summary", start_at=datetime(2026, 10, 1, tzinfo=MSK)))
    near, new = await _nov(env, "стирка", day=26), await _nov(env, "стирка", day=30)
    pairs = await chat_actions.drop.same_items(env.ctx, [new])
    assert [(a.id, b.id) for a, b in pairs] == [(new.id, near.id)], old.id
    assert (await chat_actions.items_matched(env.ctx, "стирка"))[0].id == old.id


async def test_one_name_said_twice_with_one_line_is_two_deeds(env):
    _now(env, 12)
    a, b = await _nov(env, day=25), await _nov(env, day=26)
    question = f"сегодняшнее {TITLE} сделал, закрой ещё\n• {TITLE} · чт, 26 нояб"
    assert _ids(await _asked(env, question, words=f"{TITLE}; {TITLE}")) == {a.id, b.id}
    both = f"закрой\n• {TITLE} · ср, 25 нояб\n• {TITLE} · чт, 26 нояб"
    await _nov(env, day=27)
    assert _ids(await _asked(env, both, words=f"{TITLE}; {TITLE}")) == {a.id, b.id}  # each is a line's


async def test_names_that_differ_by_a_number_are_not_one_said_twice(env):
    _now(env, 12)
    one = await _nov(env, "лаба 1 по стате", day=26)
    two = await _nov(env, "лаба 2 по стате", day=28)
    await _nov(env, "лаба 2 по стате", day=30)
    prep = await _asked(env, "закрой\n• лаба 2 по стате · сб, 28 нояб", words="лаба 1 по стате; лаба 2 по стате")
    assert _ids(prep) == {one.id, two.id}, prep.closing


# a one-digit number names the deed too: «сдал лабу 2» is not the nearer «лаба 1»
@pytest.mark.parametrize("words", ["лаба 2 по стате", "лабу 2 стат", "лаба2 стата", "лаба №2 по стате"])
async def test_the_number_picks_the_lab_over_a_nearer_one(env, words):
    _now(env, 12)
    one = await _nov(env, "лаба 1 по стате", day=26, type=ItemType.DEADLINE)
    two = await _nov(env, "лаба 2 по стате", day=28, type=ItemType.DEADLINE)
    for kind, arg in (("done", words), ("drop", "лаба 2 по стате"), ("rename", f"0 {words} -> лаба по рядам"),
                      ("move", f"- 0 30.11 {words}")):
        prep = await chat_actions.prepare(env.ctx, chat_actions.Proposed(kind, arg), "сдал лабу 2")
        assert prep.closing is not None and "лаба 2" in prep.closing, (kind, prep)
        assert "лаба 1" not in prep.closing, (kind, prep.closing)
    prep = await chat_actions.prepare(env.ctx, chat_actions.Proposed("done", "лаба по стате"), "сдал лабу")
    assert _ids(prep) == {one.id}, two.id  # no number: the nearest, as before


async def test_a_dated_lab_of_another_number_is_not_moved(env):
    _now(env, 12)
    await _nov(env, "лаба 1 по стате", day=26, type=ItemType.DEADLINE)
    await env.ctx.items.insert(Item(type=ItemType.TASK, title="лаба 2 по стате", status=ItemStatus.ACTIVE,
                                    topic="summary"))
    prep = await chat_actions.prepare(env.ctx, chat_actions.Proposed("move", "- 0 30.11 лаба 2 по стате"),
                                      "поставь лабу 2 на 30")
    assert "лаба 2" in prep.closing, prep.closing


async def test_a_better_title_still_beats_a_number(env):
    _now(env, 12)
    await _nov(env, "дз 2 по матану", day=25)
    item = await _nov(env, "отчёт по практике", day=28)
    assert (await chat_actions.items_matched(env.ctx, "отчёт по практике 2"))[0].id == item.id


# the time is the line's own, right after its date, never one of his words
async def test_a_time_in_his_own_words_is_not_the_lines(env):
    _now(env, 12)
    items = {d: await _nov(env, "лаба графики", day=d, type=ItemType.DEADLINE) for d in (26, 27)}
    items[27] = await env.ctx.items.update(items[27].copy(all_day=False, start_at=datetime(2026, 11, 27, 23, 59,
                                                                                           tzinfo=MSK)))
    for tail in (", сдал в 11:30", " - закрой, был в 11:30", " в 11:30 сдал"):
        prep = await _asked(env, f"закрой • лаба графики · до пт, 27 нояб{tail}", words="лаба графики")
        assert _ids(prep) == {items[27].id} and prep.closing.startswith("<b>Закрыть?</b>"), prep.closing


async def test_a_moved_time_offers_the_same_day_first(env):
    _now(env, 12)
    await _nov(env, "созвон по диплому", day=20)
    moved = await _at(env, 12, title="созвон по диплому")
    prep = await _asked(env, "закрой • созвон по диплому · чт, 26 нояб, 10:00", words="созвон по диплому")
    assert _ids(prep) == {moved.id}, prep.closing
    assert prep.closing.startswith("<i>На чт, 26 нояб, 10:00 открытого «созвон по диплому» нет"), prep.closing


# the model's word is a line's only when it is that line's title; the rest is on the card
@pytest.mark.parametrize("words", ["дз по стате 2 дек", "дз по стате, 2 декабря", "дз по стате · до ср, 2 дек",
                                   "дз по стате 2 задачи", "дз стат на 2 балла", "дз стат 2"])
async def test_a_number_of_a_day_or_a_count_picks_no_deed_next_to_a_line(env, words):
    _now(env, 12)
    await _nov(env, "лаба 2 по стате", day=28, type=ItemType.DEADLINE)
    item = await env.ctx.items.insert(Item(type=ItemType.DEADLINE, title="дз по стате", status=ItemStatus.ACTIVE,
                                           all_day=True, topic="itmo", start_at=datetime(2026, 12, 2, tzinfo=MSK)))
    prep = await _asked(env, "закрой • дз по стате · до ср, 2 дек", words=words)
    assert _ids(prep) == {item.id}, prep.closing


@pytest.mark.parametrize("words", ["лаба по стате 2 балла", "лаба по стате 2 дек", "лаба 1 стат, 2 задачи"])
async def test_a_count_is_no_number_of_a_lab(env, words):
    _now(env, 12)
    one = await _nov(env, "лаба 1 по стате", day=26, type=ItemType.DEADLINE)
    await _nov(env, "лаба 2 по стате", day=28, type=ItemType.DEADLINE)
    prep = await _asked(env, "закрой • лаба 1 по стате · до чт, 26 нояб", words=words)
    assert _ids(prep) == {one.id}, prep.closing


async def test_a_similar_deed_next_to_a_line_is_not_lost(env):
    _now(env, 12)
    a = await _nov(env, "лаба по стате: регрессия", day=26, type=ItemType.DEADLINE)
    b = await _nov(env, "лаба по стате: бутстрап", day=28, type=ItemType.DEADLINE)
    question = "лабу по стате сдал, закрой ещё\n• лаба по стате: бутстрап · до сб, 28 нояб"
    for words in ("лаба стат; лаба стат бутстрап", "лаба стат; лаба по стате: бутстрап"):
        assert _ids(await _asked(env, question, words=words)) == {a.id, b.id}, words


async def test_one_name_said_twice_with_the_nearest_line_is_two_deeds(env):
    _now(env, 12)
    a, b = await _nov(env, day=25), await _nov(env, day=26)
    question = f"завтрашнее {TITLE} сделал, закрой ещё\n• {TITLE} · ср, 25 нояб"
    assert _ids(await _asked(env, question, words=f"{TITLE}; {TITLE};")) == {a.id, b.id}
    assert _ids(await _asked(env, question, words=f"{TITLE};")) == {a.id}


async def test_a_farther_deed_of_another_subject_next_to_a_line_stays(env):
    _now(env, 12)
    stat, data = await _lab(env, "статистика", 28), await _lab(env, "истмуз", 26)
    question = "закрой ЛР4 по стате и\n• истмуз: ЛР4 · до чт, 26 нояб"
    assert _ids(await _asked(env, question, words="ЛР4 статистика; ЛР4 истмуз")) == {stat.id, data.id}


async def test_news_of_a_moved_lab_keeps_its_number(env):
    _now(env, 12)
    await _nov(env, "лаба 1 по стате", day=26, type=ItemType.DEADLINE)
    await _nov(env, "лаба 2 по стате", day=28, type=ItemType.DEADLINE)
    question = "лабу 2 по стате перенесли на 30.11"
    proposed = await moved_news(env.ctx, question, question)
    assert proposed is not None
    prep = await chat_actions.prepare(env.ctx, proposed, question)
    assert "лаба 2" in prep.closing and "лаба 1" not in prep.closing, prep.closing


async def test_the_lines_deed_in_loose_words_counts_as_one_of_its_lines(env):
    _now(env, 12)
    a, b = await _nov(env, day=25), await _nov(env, day=26)
    line = f"сегодняшний отчёт сдал, закрой ещё\n• {TITLE} · чт, 26 нояб"
    for words in (f"отчёт; {TITLE}", f"{TITLE}; отчёт", f"{TITLE} 25.11"):  # said twice, or of another day
        assert _ids(await _asked(env, line, words=words)) == {a.id, b.id}, words


async def test_a_loose_word_of_another_subject_stays(env):
    _now(env, 12)
    stat, data = await _lab(env, "статистика", 26), await _lab(env, "истмуз", 28)
    prep = await _asked(env, "закрой ЛР4 по стате и\n• истмуз: ЛР4 · до сб, 28 нояб", words="ЛР4 стат")
    assert _ids(prep) == {stat.id, data.id}, prep.closing


# a past event is as near as it is, only an overdue deed goes before
@pytest.mark.parametrize(("kind", "words", "question"), [
    ("done", "коллок матан", "сдал коллок по матану"),
    ("done", "коллок по матану", "вчерашний коллок сдал"),
    ("drop", "коллок", "убери коллок"),
])
async def test_yesterdays_event_beats_a_namesake_of_next_week(env, kind, words, question):
    env.ctx.clock.set(datetime(2026, 11, 26, 10, tzinfo=MSK))
    past = await _at(env, 18, day=25, title="коллок по матану")
    await _at(env, 18, day=30, title="коллок по матану")
    prep = await chat_actions.prepare(env.ctx, chat_actions.Proposed(kind, words), question)
    assert prep.proposed is not None and prep.proposed.arg.split(":")[0] == str(past.id), prep.closing


async def test_the_order_around_a_past_event(env):
    _now(env, 12)
    week = await _at(env, 18, day=30, title=TITLE)
    yesterday, tomorrow = await _at(env, 18, day=24, title=TITLE), await _at(env, 10, title=TITLE)
    today = await _at(env, 20, day=25, title=TITLE)
    overdue = await _nov(env, day=20, type=ItemType.DEADLINE)
    trip = await _nov(env, day=18, type=ItemType.EVENT, end=19)  # several days, over
    undated = await env.ctx.items.insert(Item(type=ItemType.TASK, title=TITLE, status=ItemStatus.ACTIVE,
                                              topic="summary"))
    found = [i.id for i in await chat_actions.items_matched(env.ctx, TITLE)]
    # yesterday's 18 h ago before tomorrow's 22 h ahead: a day away each, then by the hours
    assert found == [x.id for x in (overdue, today, yesterday, tomorrow, week, trip, undated)]
