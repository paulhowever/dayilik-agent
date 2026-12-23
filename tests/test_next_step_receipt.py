"""The next-step button: a button on a receipt he
triggered, repeated while he uses it, silent 30 days after three unpressed in a row, at most 5 a day; «⏰ Напомнить за
день» under a deadline two or more days off, «⏰ За 30 мин» under a timed item today or tomorrow. Never for a deed
without a date (the owner's rule)."""

import contextlib
from datetime import datetime, timedelta

import pytest
from aiogram.types import InlineKeyboardButton

from planner.models import Item, ItemType
from planner.services import hints
from tests.fakes import make_env, telegram_error
from tests.test_capture import news, send
from tests.test_hints_by_occasion import ending, owner, tap  # noqa: F401 - the fixture
from tests.test_runs_instance import tenant_of
from tests.conftest import MSK

TUE = datetime(2026, 10, 20, 12, 0, tzinfo=MSK)


def stata(n: str = "") -> dict:
    title = f"отчёт по стате{n}"
    return {title: {"type": "deadline", "title": title, "date": "2026-10-23"}}


async def _button(_ctx, _event) -> InlineKeyboardButton:
    return InlineKeyboardButton(text="кнопка", callback_data="x")


def offer_record(key: str = "state:offer:t") -> hints.Discover:
    return hints.Discover(key, "", "receipt", repeat=True, button=_button)


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.discover[:] = [offer_record()]
    return e


async def shown(ctx) -> bool:
    return (await hints.hint(ctx, "receipt", hints.Occasion("x")))[1] is not None


async def test_a_repeat_record_shows_again_and_again_while_pressed(env):
    for _ in range(6):
        assert await shown(env.ctx)
        await hints.pressed(env.ctx, "state:offer:t")
        env.clock.set(env.clock.now() + timedelta(days=1))  # within the day's ceiling


async def test_three_unpressed_silence_it_for_30_days(env):
    for _ in range(3):
        assert await shown(env.ctx)
    assert not await shown(env.ctx)  # the fourth
    env.clock.set(env.clock.now() + timedelta(days=29))
    assert not await shown(env.ctx)
    env.clock.set(env.clock.now() + timedelta(days=1))
    assert await shown(env.ctx)  # after 30 days it comes back, with three tries again
    assert await shown(env.ctx) and await shown(env.ctx)
    assert not await shown(env.ctx)


async def test_a_press_resets_the_count(env):
    assert await shown(env.ctx) and await shown(env.ctx)
    await hints.pressed(env.ctx, "state:offer:t")
    assert await shown(env.ctx) and await shown(env.ctx) and await shown(env.ctx)


async def test_at_most_five_a_day_per_person(env, tmp_path):
    for _ in range(5):
        assert await shown(env.ctx)
        await hints.pressed(env.ctx, "state:offer:t")
    assert not await shown(env.ctx)
    guest = await tenant_of(env.ctx, tmp_path)
    try:
        guest.discover[:] = [offer_record()]
        assert await shown(guest)  # his own ceiling
    finally:
        await guest.db.close()
    env.clock.set(env.clock.now() + timedelta(days=1))
    assert await shown(env.ctx)


async def test_the_switch_turns_the_buttons_off(env):
    await env.ctx.kv.set("hints", False)
    assert not await shown(env.ctx)


async def test_a_once_hint_goes_first_and_the_button_waits(env):
    env.ctx.discover[:] = [hints.Discover("state:hint:once", "строка", "receipt"), offer_record()]
    assert await hints.hint(env.ctx, "receipt", hints.Occasion("x")) == ("строка", None)
    assert await shown(env.ctx)


# --- the core's records ---

def deadline(days: int, title: str = "отчёт") -> Item:
    return Item(ItemType.DEADLINE, title, start_at=(TUE + timedelta(days=days)).replace(hour=0), all_day=True, id=7)


def timed(clock, minutes: int, title: str = "созвон") -> Item:
    return Item(ItemType.EVENT, title, start_at=clock.now() + timedelta(minutes=minutes), id=8)


async def core(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    e.ctx.discover[:] = [d for d in e.ctx.discover if d.repeat]
    clock.set(TUE)
    return e


async def button(ctx, *items: Item) -> str | None:
    b = (await hints.hint(ctx, "receipt", hints.Occasion("x", items=items)))[1]
    return b.text if b is not None else None


async def test_a_deadline_two_days_off_gets_remind_a_day_before(db, clock, tmp_path):
    e = await core(db, clock, tmp_path)
    assert await button(e.ctx, deadline(3)) == hints.REMIND_DAY
    assert await button(e.ctx, deadline(1)) is None  # tomorrow: a day before is today
    assert hints.offer_due(e.ctx, "d", deadline(3)) == TUE.replace(day=22, hour=10)


async def test_a_timed_item_today_gets_30_minutes_before(db, clock, tmp_path):
    e = await core(db, clock, tmp_path)
    assert await button(e.ctx, timed(clock, 120)) == hints.REMIND_30
    assert await button(e.ctx, timed(clock, 20)) is None  # 30 min before is past
    assert hints.offer_due(e.ctx, "h", timed(clock, 120)) == clock.now() + timedelta(minutes=90)


async def test_never_for_a_deed_without_a_date(db, clock, tmp_path):
    e = await core(db, clock, tmp_path)
    bread = Item(ItemType.TASK, "купить хлеб", id=9)
    assert await button(e.ctx, bread) is None
    assert hints.offer_due(e.ctx, "d", bread) is None and hints.offer_due(e.ctx, "h", bread) is None


async def test_no_button_when_the_item_has_its_reminder(db, clock, tmp_path):
    e = await core(db, clock, tmp_path)
    await e.ctx.db.execute("INSERT INTO reminders (chat_id, text, due_at, created_at, item_id) VALUES (?, ?, ?, ?, ?)",
                           (1, "отчёт", TUE.isoformat(), TUE.isoformat(), 7))
    assert await button(e.ctx, deadline(3)) is None


async def test_a_reminder_of_another_deed_with_the_same_title_hides_nothing(db, clock, tmp_path):
    """The reminder belongs to its item, not to its words: «напомни отчёт» or another «отчёт» keeps it."""
    e = await core(db, clock, tmp_path)
    await e.ctx.db.execute("INSERT INTO reminders (chat_id, text, due_at, created_at) VALUES (?, ?, ?, ?)",
                           (1, "отчёт", TUE.isoformat(), TUE.isoformat()))
    await e.ctx.db.execute("INSERT INTO reminders (chat_id, text, due_at, created_at, item_id) VALUES (?, ?, ?, ?, ?)",
                           (1, "отчёт", TUE.isoformat(), TUE.isoformat(), 99))
    assert await button(e.ctx, deadline(3)) == hints.REMIND_DAY


async def test_a_guest_gets_them_in_his_own_base(db, clock, tmp_path):
    e = await core(db, clock, tmp_path)
    guest = await tenant_of(e.ctx, tmp_path)
    try:
        guest.discover[:] = [d for d in guest.discover if not d.first_day]  # his first day is behind him
        assert await button(guest, deadline(3)) == hints.REMIND_DAY
    finally:
        await guest.db.close()


# --- through the dispatcher: the receipt, the press, «Отменить» ---

def labels(sent) -> list[str]:
    return [b.text for row in sent.kb.inline_keyboard for b in row] if sent.kb else []


async def test_the_receipt_press_and_cancel(owner):  # noqa: F811 - the fixture
    owner.clock.set(TUE)
    owner.ctx.discover[:] = [d for d in owner.ctx.discover if d.repeat]
    owner.llm.rules = stata()
    owner.llm.responses["assistant"] = news(lines="отчёт по стате к пт")
    await send(owner, "отчёт по стате к пт", msg_id=401)
    receipt = owner.tg.sent[-1]
    assert hints.REMIND_DAY in labels(receipt)
    await tap(owner, receipt, ending(receipt.buttons(), ":d"))
    said = owner.tg.sent[-1]
    assert said is not receipt and "Напомню чт" in said.text and "10:00" in said.text
    row = await owner.ctx.db.fetchone("SELECT * FROM reminders")
    assert row["text"] == "отчёт по стате" and row["due_at"].startswith("2026-10-22T10:00")
    assert hints.REMIND_DAY not in labels(receipt)  # pressed: gone, «Не то» stays
    assert any(b.startswith("cap:") for b in receipt.buttons())
    await tap(owner, said, ending(said.buttons(), f"rm:x:{row['id']}"))
    assert await owner.ctx.db.fetchone("SELECT * FROM reminders") is None


async def test_three_receipts_unpressed_the_fourth_has_none(owner):  # noqa: F811 - the fixture
    owner.clock.set(TUE)
    owner.ctx.discover[:] = [d for d in owner.ctx.discover if d.repeat]
    for n in range(4):
        owner.llm.rules = stata(f" {n}")
        owner.llm.responses["assistant"] = news(lines=f"отчёт по стате {n} к пт")
        await send(owner, f"отчёт по стате {n} к пт", msg_id=410 + n)
        assert (hints.REMIND_DAY in labels(owner.tg.sent[-1])) == (n < 3)


async def test_a_receipt_too_old_to_edit_still_gets_the_confirmation(owner):  # noqa: F811 - the fixture
    owner.clock.set(TUE)
    owner.ctx.discover[:] = [d for d in owner.ctx.discover if d.repeat]
    owner.llm.rules = stata()
    owner.llm.responses["assistant"] = news(lines="отчёт по стате к пт")
    await send(owner, "отчёт по стате к пт", msg_id=420)
    receipt, before = owner.tg.sent[-1], len(owner.tg.sent)
    owner.tg.fail_next("edit", LookupError("message can no longer be edited"))
    await tap(owner, receipt, ending(receipt.buttons(), ":d"))
    new = owner.tg.sent[before:]
    assert len(new) == 1 and "Напомню" in new[0].text and labels(new[0]) == ["Отменить"]
    assert await owner.ctx.db.fetchval("SELECT COUNT(*) FROM reminders") == 1


async def test_a_receipt_that_never_went_out_spends_no_offer(owner):  # noqa: F811 - the fixture
    owner.clock.set(TUE)
    owner.ctx.discover[:] = [d for d in owner.ctx.discover if d.repeat]
    owner.llm.rules = stata()
    owner.llm.responses["assistant"] = news(lines="отчёт по стате к пт")
    owner.tg.fail_next("send", telegram_error("bad_request"))
    with contextlib.suppress(Exception):
        await send(owner, "отчёт по стате к пт", msg_id=421)
    assert not any("стате" in s.text for s in owner.tg.sent)  # the receipt is what failed
    assert (await owner.ctx.kv.get(hints.OFFER_DAY) or ["", 0])[1] == 0
    assert not (await owner.ctx.kv.get(hints.OFFER_KEYS["d"]) or {}).get("misses")


async def test_a_receipt_that_never_went_out_gives_the_once_hint_back_too(owner):  # noqa: F811 - the fixture
    owner.clock.set(TUE)
    owner.ctx.discover[:] = [hints.Discover("state:hint:once", "строка", "receipt")]
    await owner.ctx.kv.set("hints", True)
    owner.llm.rules = {**stata(), **stata("2")}
    owner.llm.responses["assistant"] = news(lines="отчёт по стате к пт")
    owner.tg.fail_next("send", telegram_error("bad_request"))
    with contextlib.suppress(Exception):
        await send(owner, "отчёт по стате к пт", msg_id=431)
    assert not any("строка" in s.text for s in owner.tg.sent)
    owner.llm.responses["assistant"] = news(lines="отчёт по стате2 к пт")  # the first is already in the plan
    await send(owner, "отчёт по стате2 к пт", msg_id=432)
    assert any("строка" in s.text for s in owner.tg.sent)  # his again, shown on the next receipt


async def test_a_reminder_he_set_by_words_with_the_same_title_does_not_stop_the_press(owner):  # noqa: F811
    """«напомни отчёт по стате …» set earlier is not this deed's reminder: the press sets its own, the second
    press says «Уже напомню»."""
    owner.clock.set(TUE)
    owner.ctx.discover[:] = [d for d in owner.ctx.discover if d.repeat]
    owner.llm.rules = stata()
    owner.llm.responses["assistant"] = news(lines="отчёт по стате к пт")
    await send(owner, "отчёт по стате к пт", msg_id=430)
    receipt = owner.tg.sent[-1]
    await owner.ctx.db.execute("INSERT INTO reminders (chat_id, text, due_at, created_at) VALUES (?, ?, ?, ?)",
                               (1, "отчёт по стате", TUE.replace(hour=18).isoformat(), TUE.isoformat()))
    data = ending(receipt.buttons(), ":d")
    await tap(owner, receipt, data)
    rows = await owner.ctx.db.fetchall("SELECT * FROM reminders WHERE item_id IS NOT NULL")
    assert len(rows) == 1 and rows[0]["due_at"].startswith("2026-10-22T10:00")
    assert "Напомню чт" in owner.tg.sent[-1].text
    await tap(owner, receipt, data)  # the same press again (a stale keyboard): one reminder still
    assert await owner.ctx.db.fetchval("SELECT COUNT(*) FROM reminders WHERE item_id IS NOT NULL") == 1
