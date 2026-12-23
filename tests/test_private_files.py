"""A person's files are readable by the bot's own user only: folders 700, files 600."""

from __future__ import annotations

import os
import stat

import pytest

from planner import app
from planner.context import build_tenant
from planner.storage import person_layout
from tests.fakes import FakeMessenger, ScriptedLLM, make_env

GUEST = 5550701


@pytest.fixture
def usual_umask():
    """The server's usual umask (755 / 644), whatever the test runner's is; put back afterwards."""
    old = os.umask(0o022)
    yield
    os.umask(old)


def mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


async def test_a_person_s_folder_and_base_made_by_the_bot_are_private(
        usual_umask, monkeypatch, db, clock, tmp_path):
    monkeypatch.setattr(app, "setup_logging", lambda: None)
    monkeypatch.setenv("BOT_TOKEN", "")
    with pytest.raises(SystemExit):  # the real start, as far as it goes without a token
        await app.main()

    env = await make_env(db, clock, data_dir=str(tmp_path / "data"))
    layout = person_layout(env.ctx.settings, GUEST)
    guest = await build_tenant(env.ctx, GUEST, tg=FakeMessenger(chat_id=GUEST),
                               llm=ScriptedLLM(db, clock), features=[])
    try:
        await guest.kv.set("owner_name", "Гость")  # a write, so the -wal holds rows
        for folder in (tmp_path / "data", layout.root.parent, layout.root):
            assert mode(folder) == 0o700, folder
        for file in (layout.db, f"{layout.db}-wal"):
            assert mode(file) == 0o600, file
    finally:
        await guest.db.close()
