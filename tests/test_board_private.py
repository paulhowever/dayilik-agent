"""The plan message of a private chat: a guest's three days, made silently and pinned once by
the bot outside his quiet hours, edited in place since; his own group's summary pinned once; never a pin in the
owner's group."""

from datetime import datetime
from zoneinfo import ZoneInfo

from planner.features.board import BoardFeature, service
from planner.models import Item, ItemStatus, ItemType
from planner.context import build_tenant
from tests.fakes import FakeMessenger, ScriptedLLM, make_env
from tests.test_tenants import UID, tenant_of

MSK = ZoneInfo("Europe/Moscow")
GROUP = -1005550001


def deed(title: str, day: int, hour: int = 15) -> Item:
    return Item(type=ItemType.EVENT, title=title, topic="summary", status=ItemStatus.ACTIVE,
                start_at=datetime(2026, 10, day, hour, 0, tzinfo=MSK), all_day=False)


async def guest(db, clock, tmp_path, *, chat_id=None):
    e = await make_env(db, clock, data_dir=str(tmp_path), features=[BoardFeature(delay=None)])
    board = BoardFeature(delay=None)
    t = await tenant_of(e.ctx, tmp_path, features=[board], chat_id=chat_id)
    return e, t, board


async def test_his_three_days_are_made_silently_once_and_pinned_once(db, clock, tmp_path):
    _, t, board = await guest(db, clock, tmp_path)
    tg = t.tg
    assert isinstance(tg, FakeMessenger)
    try:
        await board.board(t).refresh(t)
        assert tg.sent == [] and tg.pins == []  # nothing in the window: no empty message pinned

        await t.items.insert(deed("созвон с куратором", 17))  # tomorrow (the clock stands on a Friday)
        await board.board(t).refresh(t)
        [plan] = tg.sent
        assert plan.chat_id in (None, UID) and plan.thread_id is None
        assert plan.text.startswith("🗂 <b>План</b> · сегодня 0, завтра 1") and "созвон с куратором" in plan.text
        assert tg.pins == [(plan.msg_id, UID)]

        await board.board(t).refresh(t)  # nothing changed: no edit, no new message
        await t.items.insert(deed("зал", 18, 12))
        await board.board(t).refresh(t)
        assert len(tg.sent) == 1 and tg.pins == [(plan.msg_id, UID)]  # edited in place, not pinned again
        assert "зал" in tg.messages[plan.msg_id].text
    finally:
        await t.db.close()


async def test_nothing_is_made_in_his_quiet_hours(db, clock, tmp_path):
    _, t, board = await guest(db, clock, tmp_path)
    try:
        await t.kv.set("quiet_hours", "11:00-13:00")  # it is 12:00
        await t.items.insert(deed("созвон", 17))
        await board.board(t).refresh(t)
        assert t.tg.sent == []
        await t.kv.set("quiet_hours", "23:30-08:00")
        await board.board(t).refresh(t)
        assert len(t.tg.sent) == 1 and len(t.tg.pins) == 1
    finally:
        await t.db.close()


async def test_a_deleted_message_comes_back_with_the_next_change_and_pins_off_take_it_away(db, clock, tmp_path):
    _, t, board = await guest(db, clock, tmp_path)
    try:
        await t.items.insert(deed("созвон", 17))
        await board.board(t).refresh(t)
        first = t.tg.sent[0].msg_id
        t.tg.fail_next("edit", LookupError("gone"))
        await t.items.insert(deed("зал", 18))
        await board.board(t).refresh(t)
        second = t.tg.sent[-1].msg_id
        assert second != first and [m for m, _ in t.tg.pins] == [first, second]

        await t.kv.set("bot_pins", False)  # «не хочу закреп»: without it the message would scroll away
        await board.board(t).refresh(t)
        assert t.tg.unpins == [(second, UID)] and second in t.tg.deleted
        await t.items.insert(deed("ещё", 18, 18))
        await board.board(t).refresh(t)
        assert t.tg.sent[-1].msg_id == second  # no new one
    finally:
        await t.db.close()


async def test_in_his_own_group_the_summary_is_pinned_and_his_private_one_goes(db, clock, tmp_path):
    e, t, board = await guest(db, clock, tmp_path)
    await t.items.insert(deed("созвон", 17))
    await board.board(t).refresh(t)
    private = t.tg.sent[0].msg_id
    moved = await build_tenant(e.ctx, UID, tg=FakeMessenger(chat_id=GROUP), db=t.db, llm=ScriptedLLM(t.db, clock),
                               features=[board], chat_id=GROUP)  # his context in his group, on his base (move)
    try:
        await moved.topics.upsert(500, "План", "summary")
        await board.board(moved).refresh(moved)
        assert moved.tg.unpins == [(private, UID)] and private in moved.tg.deleted
        [summary] = moved.tg.sent
        assert summary.thread_id == 500 and moved.tg.pins == [(summary.msg_id, GROUP)]
        await board.board(moved).refresh(moved)
        assert len(moved.tg.pins) == 1
    finally:
        await t.db.close()


async def test_the_owner_s_group_never_gets_a_pin(db, clock):
    board = BoardFeature(delay=None)
    e = await make_env(db, clock, features=[board])
    await e.ctx.topics.upsert(10, "summary")
    await e.ctx.topics.upsert(20, "itmo (study)")
    await e.ctx.items.insert(deed("созвон", 17))
    await board.board(e.ctx).refresh(e.ctx)
    assert e.tg.sent and e.tg.pins == [] and not await service.pins(e.ctx)


async def test_his_group_gets_no_empty_plan_and_nothing_in_his_quiet_hours(db, clock, tmp_path):
    e, t, board = await guest(db, clock, tmp_path, chat_id=GROUP)
    try:
        await t.topics.upsert(500, "План", "summary")
        await board.board(t).refresh(t)
        assert t.tg.sent == [] and t.tg.pins == []  # nothing in his plan: no «—» days pinned
        await t.kv.set("quiet_hours", "11:00-13:00")  # it is 12:00 (a deploy's start at 05:00 is in the default)
        await t.items.insert(deed("созвон", 17))
        await board.board(t).refresh(t)
        assert t.tg.sent == []
        await t.kv.set("quiet_hours", "23:30-08:00")
        await board.board(t).refresh(t)
        assert len(t.tg.sent) == 1 and t.tg.pins == [(t.tg.sent[0].msg_id, GROUP)]
    finally:
        await t.db.close()


async def test_a_message_of_a_group_he_left_is_never_edited_in_the_next(db, clock, tmp_path):
    _, t, board = await guest(db, clock, tmp_path, chat_id=GROUP)
    try:
        await t.topics.upsert(500, "План", "summary")
        await t.items.insert(deed("созвон", 17))
        await t.kv.set(service.STATE, {"summary": {"id": 42, "thread": 500, "chat": -1009990000, "hash": "x"}})
        await board.board(t).refresh(t)
        assert [m for m in t.tg.messages.values() if m.edits] == [] and t.tg.sent[-1].msg_id != 42
    finally:
        await t.db.close()


async def test_his_window_follows_plan_pin_days_at_once(db, clock, tmp_path):
    """The Mini App's «Дней в окне» (plan_pin_days) redraws his private message now, not at the next deed."""
    from planner.services.setting_save import save_setting

    _, t, board = await guest(db, clock, tmp_path)
    try:
        await t.items.insert(deed("созвон", 17))
        await t.items.insert(deed("дедлайн курсача", 20))  # four days ahead: outside three days
        await board.board(t).refresh(t)
        [plan] = t.tg.sent
        assert "дедлайн курсача" not in plan.text
        await save_setting(t, "plan_pin_days", 5)
        assert len(t.tg.sent) == 1 and "дедлайн курсача" in t.tg.messages[plan.msg_id].text  # edited in place
    finally:
        await t.db.close()


async def test_pins_off_in_his_group_takes_the_bot_s_pins_off_and_keeps_the_messages(db, clock, tmp_path):
    from planner.services.setting_save import save_setting

    e, t, board = await guest(db, clock, tmp_path)
    moved = await build_tenant(e.ctx, UID, tg=FakeMessenger(chat_id=GROUP), db=t.db, llm=ScriptedLLM(t.db, clock),
                               features=[board], chat_id=GROUP)
    try:
        await moved.topics.upsert(500, "План", "summary")
        await moved.items.insert(deed("созвон", 17))
        await board.board(moved).refresh(moved)
        [summary] = moved.tg.sent
        assert moved.tg.pins == [(summary.msg_id, GROUP)]
        await save_setting(moved, "bot_pins", False)
        assert (summary.msg_id, GROUP) in moved.tg.unpins and summary.msg_id not in moved.tg.deleted
        await moved.items.insert(deed("зал", 18))
        await board.board(moved).refresh(moved)
        assert moved.tg.pins == [(summary.msg_id, GROUP)]  # not pinned again
    finally:
        await t.db.close()


async def test_a_refused_telegram_call_does_not_fail_his_save(db, clock, tmp_path):
    """The setting is saved and journaled before its hook; Telegram's refusal leaves the board dirty."""
    from planner.services.setting_save import save_setting

    _, t, board = await guest(db, clock, tmp_path)
    try:
        await t.items.insert(deed("созвон", 17))
        await board.board(t).refresh(t)

        async def refused(*_a, **_k):
            raise TimeoutError("telegram")

        t.tg.edit = refused  # type: ignore[method-assign]
        await save_setting(t, "plan_pin_days", 5)
        assert await t.kv.get("plan_pin_days") == 5
    finally:
        await t.db.close()
