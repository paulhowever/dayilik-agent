"""The share mark `meta.share`: the mark, and /undo taking it back."""

import pytest

from planner.features import load_features
from planner.models import Item, ItemStatus, ItemType
from planner.services import share
from tests.fakes import CHAT, make_env, wired


@pytest.fixture
async def env(db, clock, tmp_path):
    e = await make_env(db, clock, features=load_features(("group",)), group_chat_id=-1009990001, data_dir=str(tmp_path))
    async with wired(e):
        yield e


async def _item(env, title="лаба 3 вычгем", **meta) -> Item:
    item = Item(type=ItemType.TASK, title=title, topic="itmo", status=ItemStatus.ACTIVE, source_chat_id=CHAT,
                source_msg_id=300, meta=meta)
    async with env.ctx.actions.group("create", "user") as g:
        return await g.save(None, item)


async def test_an_item_is_unmarked_until_shared():
    assert share.shared_with(Item(type=ItemType.TASK, title="x")) == []


async def test_share_marks_once_and_unshare_takes_the_circle_off(env):
    lab = await _item(env)
    await share.share(env.ctx, [lab], "группа")
    await share.share(env.ctx, [lab], "группа")  # twice: one mark
    assert share.shared_with(await env.ctx.items.get(lab.id)) == ["группа"]
    await share.share(env.ctx, [lab], "другие")
    await share.unshare(env.ctx, [lab], "группа")
    assert share.shared_with(await env.ctx.items.get(lab.id)) == ["другие"]
    await share.unshare(env.ctx, [lab], "другие")
    assert "share" not in (await env.ctx.items.get(lab.id)).meta


async def test_share_and_unshare_are_undone_by_undo(env):
    lab = await _item(env, subject="стата")
    await share.share(env.ctx, [lab], "группа")
    await share.unshare(env.ctx, [lab], "группа")
    await env.ctx.actions.undo()  # the unshare: the mark is back
    assert share.shared_with(await env.ctx.items.get(lab.id)) == ["группа"]
    await env.ctx.actions.undo()  # the share
    assert share.shared_with(await env.ctx.items.get(lab.id)) == []
    assert (await env.ctx.items.get(lab.id)).meta.get("subject") == "стата"


async def test_share_joins_the_group_of_the_owners_action_and_one_undo_takes_all(env):
    a, b = await _item(env, "а"), await _item(env, "б")
    async with env.ctx.actions.group("create", "user") as g:
        gid = g.id
    await share.share(env.ctx, [a, b], "группа", group_id=gid)
    await env.ctx.actions.undo(group_id=gid)
    assert [share.shared_with(await env.ctx.items.get(i.id)) for i in (a, b)] == [[], []]
