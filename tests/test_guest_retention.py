"""Less is kept of another person: line snapshots (segments) and
the journal for 30 days, the assistant's dialog for one day. The owner's are kept as before."""

from datetime import UTC, datetime, timedelta

from aiogram.types import Chat, Message, Update, User

from planner.models import IncomingMessage
from planner.services.housekeeping import housekeeping
from tests.fakes import CHAT, make_env, prod_guest_features
from tests.test_capture import news
from tests.test_runs_instance import tenant_of
from tests.test_tenants import UID, dm, feed, live_pair


def ago(ctx, **delta) -> str:
    return (ctx.clock.now() - timedelta(**delta)).isoformat()


async def column(ctx, sql: str) -> list:
    return [r[0] for r in await ctx.db.fetchall(sql)]


async def message(ctx, msg_id: int, sent: str, edited: str | None = None) -> None:
    await ctx.db.execute("INSERT INTO messages (chat_id, msg_id, date, edited_date, kind, text)"
                         " VALUES (?, ?, ?, ?, 'text', 'x')", (UID, msg_id, sent, edited))
    await ctx.db.execute("INSERT INTO segments (chat_id, msg_id, idx, line_hash, text) VALUES (?, ?, 0, 'h', 'x')",
                         (UID, msg_id))


async def entry(ctx, group: str, ts: str) -> None:
    await ctx.db.execute("INSERT INTO journal (ts, group_id, action, actor) VALUES (?, ?, 'create', 'user')",
                         (ts, group))


async def fill(ctx) -> None:
    await message(ctx, 1, ago(ctx, days=31))
    await message(ctx, 2, ago(ctx, days=29))
    await message(ctx, 3, ago(ctx, days=60), edited=ago(ctx, days=2))  # edited lately: the diff needs its lines
    await entry(ctx, "old", ago(ctx, days=31))
    await entry(ctx, "fresh", ago(ctx, days=29))
    await entry(ctx, "joined", ago(ctx, days=31))  # one group goes whole or stays whole
    await entry(ctx, "joined", ago(ctx, days=29))
    for hours in (30, 2):
        await ctx.db.execute("INSERT INTO assistant_turns (chat_id, thread_id, role, text, created_at)"
                             " VALUES (?, NULL, 'user', 'q', ?)", (UID, ago(ctx, hours=hours)))


async def test_a_person_s_old_lines_journal_and_dialog_go(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        await fill(t)
        removed = await housekeeping(t)
        assert (removed.get("segments"), removed.get("journal"), removed.get("assistant_turns")) == (1, 1, 1)
        assert await column(t, "SELECT msg_id FROM segments ORDER BY msg_id") == [2, 3]
        assert await column(t, "SELECT group_id FROM journal ORDER BY id") == ["fresh", "joined", "joined"]
        assert await column(t, "SELECT COUNT(*) FROM messages") == [3]  # raw messages are not covered here
    finally:
        await t.db.close()


async def test_the_owner_keeps_all_of_it(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    await fill(e.ctx)
    await e.ctx.db.execute("UPDATE assistant_turns SET chat_id = ?", (CHAT,))
    assert await housekeeping(e.ctx) == {}
    assert await column(e.ctx, "SELECT COUNT(*) FROM segments") == [3]
    assert await column(e.ctx, "SELECT COUNT(*) FROM journal") == [4]
    assert await column(e.ctx, "SELECT COUNT(*) FROM assistant_turns") == [2]


async def edit(e, msg_id: int, text: str) -> None:
    e.n += 1
    msg = Message(message_id=msg_id, date=datetime(2026, 10, 16, 9, 0, tzinfo=UTC), chat=Chat(id=UID, type="private"),
                  from_user=User(id=UID, is_bot=False, first_name="B"), text=text,
                  edit_date=int(e.t.clock.now().timestamp()))
    await e.dp.feed_update(e.bot, Update(update_id=e.n, edited_message=msg))


async def recorded(e) -> None:
    e.t.llm.responses["assistant"] = news(lines="дз вычгем до 24.11")
    await feed(e, dm(UID, "дз вычгем до 24.11", 5))
    assert [i.title for i in await e.t.items.by_source(UID, 5)] == ["дз вычгем до 24.11"]


async def test_an_edit_of_a_31_day_old_message_makes_no_second_item(db, clock, tmp_path):
    e = await live_pair(db, clock, tmp_path, owner_features=[], tenant_features=prod_guest_features())
    try:
        await recorded(e)
        before = await e.t.items.by_source(UID, 5)
        clock.set(clock.now() + timedelta(days=31))
        assert (await housekeeping(e.t)).get("segments") == 1
        calls = len(e.t.llm.calls)
        e.t.llm.responses["assistant"] = news(lines="дз вычгем до 25.12")
        await edit(e, 5, "дз вычгем до 25.12")
        await edit(e, 5, "дз вычгем до 26.12")
        assert await e.t.items.query() == before  # no twin, and the item is as it was
        assert len(e.t.llm.calls) == calls  # his old text does not go to the model again
        said = [s for s in e.session.sends() if "больше 30 дней" in s.text]
        assert len(said) == 1 and said[0].chat_id == UID  # once per message, not per edit
    finally:
        await e.t.db.close()
        await e.bot.session.close()


async def test_the_intake_leaves_a_forgotten_message_as_it_is(db, clock, tmp_path):
    """The other way in (a person with a planner group edits a plan message): intake.handle_edit."""
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        def plan(text: str) -> IncomingMessage:
            return IncomingMessage(chat_id=UID, msg_id=7, thread_id=20, topic="itmo", date=clock.now(), text=text)

        sent = plan("сдать лабу")
        assert await t.intake.handle_message(sent)
        before = await t.items.query()
        clock.set(clock.now() + timedelta(days=31))
        await housekeeping(t)
        await t.intake.handle_edit(IncomingMessage(**{**sent.__dict__, "text": "сдать лабу\nкупить тетрадь"}))
        assert await t.items.query() == before
    finally:
        await t.db.close()


async def test_undo_of_a_fresh_group_still_works_after_the_clean_up(db, clock, tmp_path):
    e = await live_pair(db, clock, tmp_path, owner_features=[], tenant_features=prod_guest_features())
    try:
        await entry(e.t, "old", ago(e.t, days=31))
        await recorded(e)
        assert (await housekeeping(e.t)).get("journal") == 1
        await feed(e, dm(UID, "/undo", 6))
        assert [i.status.value for i in await e.t.items.by_source(UID, 5)] == ["dropped"]
    finally:
        await e.t.db.close()
        await e.bot.session.close()
