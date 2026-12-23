"""/undo takes back the owner's last action, and only that: a background sync that changed the same item after it
(my.itmo renamed or moved a class, a calendar push) is not his action and must survive the undo. Writing the whole old
snapshot back would lose the sync's change without a word."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from planner.models import Item, ItemStatus, ItemType
from tests.fakes import live_env
from tests.integration.harness import BOT_THREAD, Live

MSK = ZoneInfo("Europe/Moscow")
OLD_DAY, NEW_DAY = date(2026, 10, 20), date(2026, 10, 27)


@pytest.fixture
async def make_live(db, clock, tmp_path):
    """The prod wiring (a real Bot on a recording session, the production dispatcher), the owner's silent mode."""
    made: list[Live] = []

    async def make() -> Live:
        live = Live(await live_env(db, clock, data_dir=str(tmp_path)))
        made.append(live)
        return live

    yield make
    for live in made:
        await live.bot.session.close()


async def a_class(live, **fields) -> Item:
    """«лаба 2», active, on OLD_DAY: the item as the last sync left it."""
    item = Item(type=ItemType.EVENT, title="лаба 2 (лаба)", topic="itmo", status=ItemStatus.ACTIVE, all_day=False,
                start_at=datetime(2026, 10, 20, 11, 30, tzinfo=MSK), end_at=datetime(2026, 10, 20, 13, 0, tzinfo=MSK),
                **fields)
    return await live.ctx.items.insert(item)


async def sync_changes(live, item: Item, **changes) -> Item:
    """What a background job does to an item: one change in a «job:» group (myitmo, schedule, sport, homework)."""
    async with live.ctx.actions.group("myitmo", actor="bot", background=True) as g:
        item = await live.ctx.items.get(item.id)  # as the job reads it (the calendar push has stamped it since)
        saved = await g.save(item, item.copy(**changes))
    assert all(getattr(saved, k) == v for k, v in changes.items()), "the sync did not write"
    return saved


async def undo(live) -> str:
    mark = live.api.mark()
    await live.say("/undo", thread=BOT_THREAD)
    return live.api.texts(since=mark)[-1]


@pytest.mark.parametrize(
    ("changes", "check"),
    [
        pytest.param({"title": "лаба 2 (лаба, новая версия)"}, lambda i: i.title == "лаба 2 (лаба, новая версия)",
                     id="renamed"),
        pytest.param({"end_at": datetime(2026, 10, 27, 14, 30, tzinfo=MSK)},
                     lambda i: i.end_at == datetime(2026, 10, 27, 14, 30, tzinfo=MSK), id="its end moved"),
    ],
)
async def test_undoing_the_owners_move_keeps_what_a_sync_changed_after_it(make_live, changes, check):
    """He moved the class to the 27th; the sync then renamed it (or moved its end); /undo brings the date back and
    leaves the sync's change in place — or says that it cannot, and changes nothing."""
    live = await make_live()
    item = await a_class(live)
    moved = await live.ctx.actions.set_date(item.id, NEW_DAY)
    await sync_changes(live, moved, **changes)

    said = await undo(live)
    after = await live.ctx.items.get(item.id)
    if after.start_at.date() == OLD_DAY:  # the undo went through: the sync's change must still be there
        assert check(after), f"/undo lost the sync's change: {after.title!r} {after.end_at}"
    else:  # or it refused, honestly
        assert after.start_at.date() == NEW_DAY and "не могу" in said.lower(), said


async def test_undo_of_the_owners_last_action_alone_brings_the_whole_item_back(make_live):
    live = await make_live()
    item = await a_class(live)
    await live.ctx.actions.set_date(item.id, NEW_DAY)
    said = await undo(live)
    back = await live.ctx.items.get(item.id)
    assert (back.title, back.start_at.date(), back.end_at.date()) == ("лаба 2 (лаба)", OLD_DAY, OLD_DAY)
    assert said == "↩️ Откатил: «лаба 2 (лаба)»"


async def test_two_owner_actions_are_taken_back_one_at_a_time(make_live):
    live = await make_live()
    item = await a_class(live)
    await live.ctx.actions.set_date(item.id, NEW_DAY)
    await live.ctx.actions.update(item.id, title="лаба 2 — сдать")
    await undo(live)  # the rename goes, the move stays
    mid = await live.ctx.items.get(item.id)
    assert (mid.title, mid.start_at.date()) == ("лаба 2 (лаба)", NEW_DAY)
    await undo(live)
    last = await live.ctx.items.get(item.id)
    assert (last.title, last.start_at.date()) == ("лаба 2 (лаба)", OLD_DAY)
    assert await undo(live) == "Нечего откатывать."


async def test_a_background_job_after_the_owners_action_is_not_what_undo_takes_back(make_live):
    live = await make_live()
    item = await a_class(live)
    moved = await live.ctx.actions.set_date(item.id, NEW_DAY)
    other = await live.ctx.items.insert(Item(type=ItemType.EVENT, title="пара", topic="itmo", status=ItemStatus.ACTIVE))
    await sync_changes(live, other, title="пара (лекция)")  # a sync touching another item, after his move
    await undo(live)
    assert (await live.ctx.items.get(item.id)).start_at.date() == OLD_DAY
    assert (await live.ctx.items.get(other.id)).title == "пара (лекция)"
    assert moved.start_at.date() == NEW_DAY


async def test_undoing_the_owners_move_keeps_what_a_sync_glued_after_it(make_live):
    """The homework sync glued its task onto the class after his move; /undo takes the date back only."""
    live = await make_live()
    item = await a_class(live)
    await live.ctx.actions.set_date(item.id, NEW_DAY)
    fresh = await live.ctx.items.get(item.id)
    glue = {"uid": "hw-1", "title": "отчёт по лабе", "due": "2026-10-27", "done": False}
    await sync_changes(live, fresh, meta={**fresh.meta, "hw": glue, "teacher": "И. И."})
    await undo(live)
    after = await live.ctx.items.get(item.id)
    assert after.start_at.date() == OLD_DAY
    assert after.meta.get("hw") == glue and after.meta.get("teacher") == "И. И."
