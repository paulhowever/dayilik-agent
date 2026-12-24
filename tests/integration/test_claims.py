"""The claim contract (tests/integration/claims.py) and the harness it runs
on: a reply that claims a change has it in the base, a «nothing to change» changed nothing and what he named is so,
a proposal waits for «Да», no change goes unsaid. The rules are first shown to catch each kind of lie on a made-up
base, then run on the owner's flows through the dispatcher."""

from __future__ import annotations

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType
from tests.integration import claims
from tests.integration.claims import CHANGE, NOOP, PROPOSAL, REFUSAL, Shown, Snapshot
from tests.integration.harness import CHAT, news, says

MSK = ZoneInfo("Europe/Moscow")
TODAY = date(2026, 10, 13)
KLK = {"type": "event", "title": "клк по вч гему", "topic": "itmo", "subject": None, "stage": "do",
       "status": "active", "start_at": "2026-10-20T00:00:00+03:00", "end_at": None, "all_day": 1}


def snap(items=None, journal=None, settings=None) -> Snapshot:
    return Snapshot(items or {}, journal or {}, {}, {}, settings or {})


def row(action: str, item_id: int, before: dict | None, after: dict) -> dict:
    return {"action": action, "item_id": item_id, "before": json.dumps(before) if before else None,
            "after": json.dumps(after), "undone": 0}


def check(before, after, *shown, asked=(), about=()):
    return claims.check(before, after, list(shown), asked=list(asked), about=set(about), today=TODAY, tz=MSK)


# --- the rules on a small base -----------------------------------------------------------------------------

PROPOSED = "Перенести? клк по вч гему · вт 20.10 · itmo → на вт, 27 окт"


def test_a_change_claim_with_no_journal_row_breaks_r1():
    """The second «Да» answers «✅ перенёс» and the journal has nothing."""
    base = snap({1: KLK})
    said = Shown("edit", f"{PROPOSED}\n✅ перенёс: на вт, 27 окт", msg_id=7, before=PROPOSED)
    (problem,) = check(base, base, said)
    assert problem.startswith("R1: «✅ перенёс: на вт, 27 окт»") and "no journal row of" in problem


def test_a_change_claim_on_another_item_than_it_names_breaks_r1():
    """«Закрыть? лаба 2 …» pressed, лаба 1 closed: the row is not on the item the text names."""
    lab1 = {**KLK, "title": "лаба 1 по стате"}
    lab2 = {**KLK, "title": "лаба 2 по стате"}
    before = snap({1: lab1, 2: lab2})
    after = snap({1: {**lab1, "status": "done"}, 2: lab2}, {1: row("done", 1, lab1, {**lab1, "status": "done"})})
    said = Shown("edit", "Закрыть? лаба 2 по стате · вт 20.10\n✅ закрыл", before="Закрыть? лаба 2 по стате · вт 20.10")
    (problem,) = check(before, after, said)
    assert "no row on the item it names (лаба 2 по стате)" in problem
    asked = "Закрыть? лаба 1 по стате · вт 20.10"
    honest = Shown("edit", f"{asked}\n✅ закрыл", before=asked)
    assert check(before, after, honest) == []


def test_a_no_op_claim_while_what_he_asked_is_not_so_breaks_r2():
    """«поставь его на 27е число» → «Уже так», while клк stays on 20.10."""
    twin = {**KLK, "title": "клк по вычгем", "start_at": None, "all_day": 0}
    base = snap({1: KLK, 2: twin})
    said = Shown("send", "Уже так: клк по вычгем · itmo", msg_id=9)
    (problem,) = check(base, base, said, asked=["в itmo перенеси клк на 27е число"])
    assert problem.startswith("R2:") and "on no day, not 2026-10-27" in problem
    assert check(base, base, Shown("send", "Уже так: клк по вч гему · вт 20.10 · itmo"), asked=["клк на 20.10"]) == []


def test_a_no_op_claim_about_a_topic_reads_the_receipt_he_replied_to():
    """«Уже в itmo: ничего не менял.» names no item: it is about the receipt's."""
    base = snap({1: {**KLK, "topic": "summary"}})
    said = Shown("send", "Уже в itmo: ничего не менял.")
    problems = check(base, base, said, asked=["в itmo"], about=[1])
    assert problems and all("in summary, not itmo" in p for p in problems)  # what he asked, what it says
    assert check(snap({1: KLK}), snap({1: KLK}), said, asked=["в itmo"], about=[1]) == []


def test_a_no_op_claim_that_changed_the_base_breaks_r2():
    moved = {**KLK, "start_at": "2026-10-27T00:00:00+03:00"}
    after = snap({1: moved}, {1: row("move", 1, KLK, moved)})
    (problem, *_) = check(snap({1: KLK}), after, Shown("send", "Уже так: клк по вч гему · вт 27.10 · itmo"))
    assert problem.startswith("R2:") and "journal +1 ['move']" in problem


def test_a_line_that_the_plan_was_not_changed_breaks_r2_when_it_was():
    """It says only that nothing was changed, not that what he asked is so already: with no change it is true."""
    line = Shown("send", "Клк в четверг.\n\nПлан этим сообщением не менял.")
    moved = {**KLK, "start_at": "2026-10-27T00:00:00+03:00"}
    after = snap({1: moved}, {1: row("move", 1, KLK, moved)})
    (problem,) = check(snap({1: KLK}), after, line)
    assert problem.startswith("R2:") and "journal +1 ['move']" in problem
    assert check(snap({1: KLK}), snap({1: KLK}), line, asked=["перенеси клк на 27.10"], about=[1]) == []


def test_a_proposal_that_changed_the_base_breaks_r3():
    moved = {**KLK, "start_at": "2026-10-27T00:00:00+03:00"}
    after = snap({1: moved}, {1: row("move", 1, KLK, moved)})
    (problem,) = check(snap({1: KLK}), after, Shown("send", PROPOSED))
    assert problem.startswith("R3:")


def test_a_change_nobody_was_told_about_breaks_r5():
    (problem,) = check(snap(settings={}), snap(settings={"ask_mood": "false"}))
    assert problem.startswith("R5:")


def test_a_receipt_drawn_again_the_same_is_a_change_claim():
    """«пн» twice redraws the receipt to the same text — it looks as if it worked."""
    base = snap({1: KLK})
    receipt = "📌 клк по вч гему · вт 20.10 · itmo"
    (problem,) = check(base, base, Shown("edit", receipt, before=receipt))
    assert problem.startswith("R1:") and "drawn again, the same" in problem


@pytest.mark.parametrize(("line", "kind"), [
    ("✅ перенёс: на вт, 27 окт", CHANGE), ("📌 купить хлеб · summary", CHANGE), ("↩️ убрал", CHANGE),
    ("🗑 убрал из плана", CHANGE), ("📚 предмет: Общее языкознание", CHANGE),
    ("✅ «клк» и так на вт; второй пункт убрал", CHANGE),
    ("Перенесено на 27.10.", CHANGE), ("Готово.", CHANGE), ("Добавила в план.", CHANGE), ("Теперь клк в itmo.", CHANGE),
    ("Принято, добавлю, что это YAZ.", CHANGE), ("Закинул в itmo", CHANGE),
    ("Уже так: клк · itmo", NOOP), ("и так на вт, 27 окт: ничего не менял", NOOP), ("уже закрыто", NOOP),
    ("☑️ уже в плане: «дз вычгем до 24.11»", NOOP), ("ок, ничего не меняю", NOOP),
    ("Уже в закрепе — не трогаю.", REFUSAL), ("План этим сообщением не менял.", REFUSAL),
    ("Готово, но не менял время.", CHANGE),
    ("Перенести? клк · вт 20.10 · itmo → на 27", PROPOSAL), ("На какое число перенести клк? Напиши день.", PROPOSAL),
    ("Закрыть? лаба по стате", PROPOSAL), ("Похоже на дело. Записать в план?", PROPOSAL),
    ("Не нашёл в плане «отчёт». Напиши, как дело названо в плане.", REFUSAL),
    ("Этого я не делал: сам план не меняю. Перенести пункт — ответь на его квитанцию «в itmo».", REFUSAL),
    ("Две пары и один дедлайн.", None), ("не перенёс, а спросил", None),
])
def test_each_line_the_bot_shows_has_one_class(line, kind):
    assert claims.classify(line) == kind


@pytest.mark.parametrize(("text", "days", "time", "topic", "undated"), [
    ("поставь его на 27е число", [{date(2026, 10, 27)}], None, None, False),
    ("клк на 20.10", [{date(2026, 10, 20), date(2027, 10, 20)}], None, None, False),
    ("на 27", [{date(2026, 10, 27)}], None, None, False),
    ("18:30", [], "18:30", None, False),
    ("в itmo без даты", [], None, "itmo", True),
    ("это учёба", [], None, "itmo", False),
    ("Уже так: клк · вт 20.10 · itmo", None, None, "itmo", False),
    ("на 2 часа позже", [], None, None, False), ("в семь", [], None, None, False),
])
def test_his_words_are_read_by_a_reader_of_their_own(text, days, time, topic, undated):
    ask = claims.read_ask(text, TODAY)
    if days is not None:
        assert [set(d) for d in ask.days] == days
    assert (ask.time, ask.topic, ask.undated) == (time, topic, undated)


# --- the rules on the flows -----------------------------------------------------------------------------


async def _klk(live, day=20):
    (klk,) = await live.ctx.actions.propose([Item(
        type=ItemType.EVENT, title="клк по вч гему", topic="itmo", stage="do", status=ItemStatus.ACTIVE,
        start_at=datetime(2026, 10, day, tzinfo=MSK), all_day=True)])
    return klk


async def on_tuesday(make_live):
    live = await make_live()
    live.clock.set(datetime(2026, 10, 13, 11, 0, tzinfo=MSK))
    return live


async def test_news_its_receipt_a_date_reply_a_topic_it_has_and_not_this_keep_the_contract(make_live):
    live = await on_tuesday(make_live)
    live.gpt.strict("assistant", news("купить хлеб"))
    async with live.step() as step:
        await live.say("надо купить хлеб")
    assert step.seen == ["react 👌", "📌 купить хлеб · summary"] and "create" in str(step.diff)
    receipt = live.last_send()
    async with live.step() as step:
        await live.say("пн", reply_to=receipt)
    assert step.seen == ["✎ 📌 купить хлеб · пн 19.10 · summary"]
    async with live.step() as step:
        await live.say("в summary", reply_to=receipt)
    assert step.seen == ["Уже в summary: ничего не менял."] and not step.diff
    async with live.step() as step:
        await live.press_label("✖ Не то")
    assert step.seen == ["✎ ↩️ убрал"]


async def test_moved_news_asks_the_day_and_yes_moves_it_in_real_time(make_live):
    """«перенесли» asks the day, «на 27е» proposes, «Да» moves; a second «Да» on the same
    move changes nothing and says so."""
    live = await on_tuesday(make_live)
    klk = await _klk(live)
    live.gpt.strict("assistant", news("клк по вычгем — дата уточняется", topic="itmo"))
    async with live.step() as step:
        await live.say("клк по вычгему перенесли")
    assert step.seen[0].startswith("На какое число перенести клк по вч гему · вт 20.10 · itmo?")
    async with live.step():
        await live.say("на 27е")
    first = live.last_send()
    live.gpt.strict("assistant", says("Предлагаю перенести.", action="move", action_arg="на 27.10: клк"))
    async with live.step():
        await live.say("клк на 27.10")
    async with live.step() as step:
        await live.press_label("✅ Да", under=first)
    assert step.seen == ["✎ Перенести? клк по вч гему · вт 20.10 · itmo → на вт, 27 окт\n✅ перенёс: на вт, 27 окт"]
    assert live.clock.local((await live.ctx.items.get(klk.id)).start_at).date() == date(2026, 10, 27)
    async with live.step() as step:
        await live.press_label("✅ Да")
    assert step.seen[0].endswith("и так на вт, 27 окт: ничего не менял") and not step.diff


async def test_a_step_that_breaks_the_contract_fails_with_the_chat_it_showed(make_live):
    """The positive control: a change the bot does not say is caught (R5), with what the owner saw."""
    live = await on_tuesday(make_live)
    with pytest.raises(AssertionError, match=r"(?s)R5: the base changed.*the bot showed:\n  \(nothing\)"):
        async with live.step("a silent change"):
            await live.ctx.kv.set("ask_mood", True)


# --- the harness under it ------------------------------------------------------------------------------------


async def test_a_message_is_dated_by_the_clock_and_a_reply_quotes_the_receipt_the_bot_sent(make_live):
    live = await on_tuesday(make_live)
    live.gpt.on("assistant", news("купить хлеб"), says("ок"))
    msg = await live.say("надо купить хлеб")
    assert msg.date == live.clock.now()
    row = await live.ctx.db.fetchone("SELECT src_date FROM captures")
    assert datetime.fromisoformat(row["src_date"]) == live.clock.now()
    await live.say("а это точно на сегодня?", reply_to=live.last_send())
    assert "Он отвечает на сообщение: «📌 купить хлеб · summary»" in live.gpt.asked("assistant")[-1]


async def test_a_forward_reaches_the_bot_as_one(make_live):
    live = await on_tuesday(make_live)
    live.gpt.on("assistant", news("купить вещь до 24.11"))
    await live.forward("купить вещь", "Избранное")
    row = await live.ctx.db.fetchone("SELECT src_kind FROM captures")
    assert row["src_kind"] == "forward"
    assert "Переслано от: Избранное" in live.gpt.asked("parse")[-1]


async def test_a_strict_script_fails_a_step_that_asks_the_model_once_more_or_never(make_live):
    live = await on_tuesday(make_live)
    live.gpt.strict("assistant", says("ок"))
    async with live.step():
        await live.say("привет")
    with pytest.raises(AssertionError, match="asked for assistant once more than scripted"):
        async with live.step():
            await live.say("а ещё?")
    live.gpt.strict("assistant", says("ок"), says("и ещё"))
    with pytest.raises(AssertionError, match=r"1 scripted answer\(s\) for assistant were never asked for"):
        async with live.step():
            await live.say("привет")


async def test_seen_is_the_chat_in_order_and_a_label_presses_its_button(make_live):
    live = await on_tuesday(make_live)
    live.gpt.on("assistant", news("купить хлеб"))
    mark = live.api.mark()
    await live.say("надо купить хлеб")
    shown = await live.press_label("✖ Не то")
    assert shown.text == "📌 купить хлеб · summary" and shown.reply_markup is not None
    assert live.api.seen(since=mark) == ["react 👌", "📌 купить хлеб · summary", "✎ ↩️ убрал"]
    assert (await live.ctx.items.by_source(CHAT, live.next_msg))[0].status == ItemStatus.DROPPED
    with pytest.raises(AssertionError, match="no button «✖ Не то» on screen"):
        await live.press_label("✖ Не то")
