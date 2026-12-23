"""His own /forget whose wipe failed is not the owner's ban. «Разблокировать» never
reopens the base he asked to delete, and once the folder goes his row goes too: «Захочешь вернуться — /start»."""

import shutil

from planner.services import access as acc
from planner.storage import user_dir
from tests.fakes import OWNER
from tests.test_access import UID, env, let_in, press, said, say, texts  # noqa: F401 - env: a fixture


REAL_RMTREE = shutil.rmtree


def broken(path, *args, **kwargs):
    raise OSError("busy")


async def forget_with_a_failed_wipe(e, monkeypatch) -> None:
    monkeypatch.setattr(acc.shutil, "rmtree", broken)
    await press(e, UID, "acc:fg")  # «Да, удалить всё»
    monkeypatch.setattr(acc.shutil, "rmtree", REAL_RMTREE)


async def test_unblock_after_his_own_forget_with_a_failed_wipe_does_not_bring_his_data_back(env, monkeypatch):  # noqa: F811
    t = await let_in(env)
    await t.kv.set("memory_facts", [{"text": "то, что он просил стереть", "at": "16.10"}])
    await forget_with_a_failed_wipe(env, monkeypatch)
    assert user_dir(env.tmp, UID).exists() and said(acc.NOT_WIPED) in texts(env, UID)

    await press(env, OWNER, f"acc:ub:{UID}")  # «Разблокировать» from a /users message sent before
    assert env.ctx.tenants.get(UID) is None, "his context was reopened on the folder he asked to delete"
    row = env.access.users.get(UID)
    assert row is None or row.status != "approved"
    assert said(acc.RESTORED) not in texts(env, UID)

    text, markup = await env.access.users_view()
    assert "удаляется по его /forget" in text
    assert f"acc:ub:{UID}" not in str(markup)


async def test_his_second_forget_after_a_failed_wipe_leaves_him_free_to_come_back(env, monkeypatch):  # noqa: F811
    await let_in(env)
    await forget_with_a_failed_wipe(env, monkeypatch)

    await say(env, UID, "/forget")  # the same day, once more: now the folder goes
    await press(env, UID, "acc:fg")
    assert not user_dir(env.tmp, UID).exists()

    row = env.access.users.get(UID)
    assert row is None or not row.blocked_at(env.access.now()), "his own /forget left him banned for good"
    assert texts(env, UID)[-1] == said(acc.FORGOTTEN)  # the promise of /start, as in the first try
