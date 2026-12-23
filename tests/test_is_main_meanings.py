"""The `is_main` checks outside assistant.py, by their meanings.

Naming a topic (a receipt, a reply, /whoami) is the forum's: a person with topics hears them, a private chat — the
owner's solo mode as a guest's — does not. What the process's host has (his commands, the evening job, the study
layer he publishes, the model's pools) is `runs_instance`. The solo owner hears no topics, like a guest.
"""

from __future__ import annotations

from planner.models import Item, ItemType
from planner.services import hints
from planner.services.chat_actions import memory
from planner.services.chat_actions.move import _lies
from tests.fakes import make_env
from tests.test_runs_instance import solo_ctx, tenant_of


def _itmo() -> Item:
    return Item(type=ItemType.TASK, title="лаба", topic="itmo")


async def test_the_topic_after_a_title_is_the_forums(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        assert _lies(e.ctx, _itmo(), ("summary",)) == " · itmo"  # the owner's forum: always, as it was
        assert _lies(t, _itmo(), ("summary",)) == ""  # a guest without topics: nothing, as it was
        assert _lies(t, _itmo(), ("summary", "itmo")) == " · itmo"
    finally:
        await t.db.close()
    solo = await solo_ctx(db, clock, tmp_path / "solo")
    assert _lies(solo, _itmo(), ("summary",)) == ""  # his private chat has no topics to name


async def test_nothing_kept_names_the_bot_topic_only_in_a_forum(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        assert await memory.memory_command(e.ctx, "") == memory.NOTHING_KEPT
        assert await memory.memory_command(t, "") == memory.NOTHING_KEPT_PERSON
    finally:
        await t.db.close()
    solo = await solo_ctx(db, clock, tmp_path / "solo")
    assert await memory.memory_command(solo, "") == memory.NOTHING_KEPT_PERSON


async def test_first_day_hints_are_a_guests_never_the_hosts(db, clock, tmp_path):
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        assert await hints.offer(e.ctx, "receipt", hints.Occasion()) == ""
        assert await hints.offer(t, "receipt", hints.Occasion()) == hints.FIRST_RECEIPT
        assert await hints.offer(t, "receipt", hints.Occasion()) == ""  # once in his life
    finally:
        await t.db.close()
    solo = await solo_ctx(db, clock, tmp_path / "solo")
    assert await hints.offer(solo, "receipt", hints.Occasion()) == ""  # he set the bot up himself


# --- commit B: capture and study ---


async def test_the_kept_toast_speaks_of_a_pin_only_in_a_forum(db, clock, tmp_path):
    from planner.services import capture

    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        assert await capture.kept_toast(e.ctx) in (capture.KEPT_TOAST, capture.KEPT_TOAST_BOARD)
        assert await capture.kept_toast(t) == capture.KEPT_TOAST_PERSON
    finally:
        await t.db.close()
    solo = await solo_ctx(db, clock, tmp_path / "solo")
    assert await capture.kept_toast(solo) == capture.KEPT_TOAST_PERSON


async def test_a_stray_in_the_receipt_names_its_topic_only_in_a_forum(db, clock, tmp_path):
    from planner.services import capture

    kept = [Item(id=7, type=ItemType.TASK, title="лаба", topic="itmo")]
    e = await make_env(db, clock, data_dir=str(tmp_path))
    t = await tenant_of(e.ctx, tmp_path)
    try:
        assert "уже есть в itmo" in capture.receipt_text(e.ctx, [], kept, topic="it")
        assert "уже есть в плане" in capture.receipt_text(t, [], kept, topic="it")
    finally:
        await t.db.close()
    solo = await solo_ctx(db, clock, tmp_path / "solo")
    assert "уже есть в плане" in capture.receipt_text(solo, [], kept, topic="it")


async def test_the_owner_gets_his_pairs_once_the_study_layer_is_a_guests(db, clock, tmp_path):
    """The host publishes the group's layer from his my.itmo: his /day, morning and capture never get it twice."""
    from planner.features.study import STUDY_LAYER, StudyFeature, capture_roles, day_section, layer, morning_section
    from tests.test_study import owner_with_layer

    e = await owner_with_layer(db, clock, tmp_path)
    o = e.ctx
    assert o.extras.get(STUDY_LAYER) is not None and layer(o) is None
    assert day_section not in o.day_sections and morning_section not in o.morning_sections
    assert capture_roles not in o.capture_roles
    t = await tenant_of(o, tmp_path, features=[StudyFeature()])
    try:
        assert day_section in t.day_sections and morning_section in t.morning_sections
        assert capture_roles in t.capture_roles
    finally:
        await t.db.close()


async def test_the_forums_me_is_wishes_not_deeds_a_private_chats_me_is_his(db, clock, tmp_path):
    from planner.features.study import deeds
    from planner.models import ItemStatus

    wish = Item(type=ItemType.TASK, title="поехать в горы", topic="me", status=ItemStatus.ACTIVE)
    e = await make_env(db, clock, data_dir=str(tmp_path))
    await e.ctx.items.insert(wish)
    assert "поехать в горы" not in await deeds.deeds_text(e.ctx)
    t = await tenant_of(e.ctx, tmp_path)
    try:
        await t.items.insert(wish)
        assert "поехать в горы" in await deeds.deeds_text(t)
    finally:
        await t.db.close()
