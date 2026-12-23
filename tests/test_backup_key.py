"""A person's own backup key, data/users/<id>/backup.key. The bot makes it the
first time his context starts (600, random, never derived from anything), keeps it as it is after that, and /forget
takes it with his folder; the owner has none, his copies stay as they were. deploy/localbackup.sh encrypts the
person's copies with it (tests/test_deploy_scripts.py)."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from types import SimpleNamespace

from planner.context import build_tenant
from planner.services.access.decisions import wipe
from planner.storage import BACKUP_KEY, owner_layout, person_layout
from tests.fakes import OWNER, FakeMessenger, ScriptedLLM, make_env

GUEST = 5550702


async def _start(env, db, clock, uid: int = GUEST) -> Path:
    guest = await build_tenant(env.ctx, uid, tg=FakeMessenger(chat_id=uid), llm=ScriptedLLM(db, clock),
                               features=[])
    await guest.db.close()
    return person_layout(env.ctx.settings, uid).root / BACKUP_KEY


async def test_a_person_s_first_start_makes_his_backup_key_readable_by_the_bot_only(db, clock, tmp_path):
    old = os.umask(0o022)  # the server's usual one: the key is 600 whatever the umask
    try:
        env = await make_env(db, clock, data_dir=str(tmp_path / "data"))
        key = await _start(env, db, clock)
    finally:
        os.umask(old)
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert re.fullmatch(r"[0-9a-f]{64}\n", key.read_text())  # 32 random bytes, the one line openssl reads


async def test_the_key_is_kept_across_restarts_and_differs_per_person(db, clock, tmp_path):
    env = await make_env(db, clock, data_dir=str(tmp_path / "data"))
    key = await _start(env, db, clock)
    first = key.read_text()
    assert (await _start(env, db, clock)).read_text() == first  # a new key would lock his older copies away
    assert (await _start(env, db, clock, GUEST + 1)).read_text() != first


async def test_the_owner_gets_no_backup_key(db, clock, tmp_path):
    env = await make_env(db, clock, data_dir=str(tmp_path / "data"))
    await _start(env, db, clock)
    assert not (owner_layout(env.ctx.settings).root / BACKUP_KEY).exists()


async def test_a_key_that_cannot_be_written_does_not_stop_his_start(db, clock, tmp_path, monkeypatch):
    env = await make_env(db, clock, data_dir=str(tmp_path / "data"))
    real_open = os.open

    def refuse(path, *a, **k):
        if str(path).endswith(BACKUP_KEY):
            raise PermissionError("read-only")
        return real_open(path, *a, **k)

    monkeypatch.setattr("planner.storage.os.open", refuse)
    key = await _start(env, db, clock)  # localbackup.sh makes it that night instead
    assert not key.exists()


async def test_forget_takes_his_key_with_his_folder(db, clock, tmp_path):
    env = await make_env(db, clock, data_dir=str(tmp_path / "data"))
    key = await _start(env, db, clock)
    folder = key.parent
    acc = SimpleNamespace(owner_id=OWNER, _folder=lambda uid: folder, main=env.ctx)
    assert await wipe(acc, GUEST)  # type: ignore[arg-type]
    assert not key.exists() and not folder.exists()
