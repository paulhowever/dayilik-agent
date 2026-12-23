"""The start after a deploy: `app.main` up to polling, on a base of an earlier deploy, with the owner's features.

A green CI is not a bot that comes up: unit tests reach little of `app.main`, and the migrations run on the base in use
at every start. Here the real entry point runs on a temp data folder with a recording Bot (nothing leaves the machine);
only
`Dispatcher.start_polling` is replaced, by a stub that records how it was called.
"""

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiogram import Dispatcher

from planner import app, context, liveness, migrations
from planner.db import Database
from planner.migrations import CORE_MIGRATIONS
from tests.fakes import CHAT, OWNER
from tests.tg_session import recording_bot


@pytest.fixture
def boot(tmp_path, monkeypatch):
    """boot() runs app.main once on tmp_path/data and returns what it built; call it again for the next start."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.chdir(tmp_path)  # no .env of the developer's machine
    for key, value in {"BOT_TOKEN": "123456:TESTtoken", "OWNER_ID": OWNER, "PLANNER_CHAT_ID": CHAT,
                       "DATA_DIR": data}.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(liveness, "TELEGRAM", None)  # app.main installs a module-level gate
    monkeypatch.setattr(app, "setup_logging", lambda: None)  # it would change the loggers' levels for the session

    async def go():
        bot, session = recording_bot()
        session.responses["GetChat"] = SimpleNamespace(pinned_message=None)  # the start reads the pinned plan
        built = SimpleNamespace(session=session, ctx=None, polling=None, applied=[])
        real_build, real_migrate = app.build_context, migrations.migrate

        async def spy_build(*args, **kwargs):
            built.ctx = await real_build(*args, **kwargs)
            return built.ctx

        async def spy_migrate(db, owner, steps):
            done = await real_migrate(db, owner, steps)
            built.applied.append((owner, done))
            return done

        async def polling(dp, bot_, **kwargs):
            built.polling = SimpleNamespace(dp=dp, kwargs=kwargs)

        monkeypatch.setattr(app, "Bot", lambda *a, **kw: bot)
        monkeypatch.setattr(app, "build_context", spy_build)
        monkeypatch.setattr(migrations, "migrate", spy_migrate)  # Database.connect looks it up at call time
        monkeypatch.setattr(context, "migrate", spy_migrate)  # build_context imported it by name
        async def connect(db):
            opened.append(db)  # before connecting: a migration that fails leaves the connection open
            await real_connect(db)

        opened: list[Database] = []
        real_connect = Database.connect
        monkeypatch.setattr(Dispatcher, "start_polling", polling)
        monkeypatch.setattr(Database, "connect", connect)
        try:
            await app.main()
        except BaseException:  # a start that fails must fail the test, not hang the run on a database thread
            if built.ctx is not None and built.ctx.scheduler is not None:
                built.ctx.scheduler.shutdown()
            raise
        finally:
            for db in opened:
                await db.close()
        return built

    go.data = data
    go.base = data / "users" / str(OWNER) / "planner.db"  # where the start puts the owner's base
    return go


def dump(path: Path) -> list[str]:
    with sqlite3.connect(path) as conn:
        return list(conn.iterdump())


def applied_by_owner(built) -> dict[str, list[str]]:
    return dict(built.applied)


async def test_a_clean_install_starts_too_and_a_restart_of_it_changes_nothing(boot):
    built = await boot()  # no base yet: the schema is created, the owner's defaults seeded
    assert built.ctx.failed_features == [] and built.session.sends() == []
    assert applied_by_owner(built)["core"] == [name for name, _ in CORE_MIGRATIONS]
    before = dump(boot.base)
    again = await boot()
    assert all(done == [] for _, done in again.applied)
    assert dump(boot.base) == before
