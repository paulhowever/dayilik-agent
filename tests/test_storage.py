"""The owner's data moves from data/ to data/users/<OWNER_ID>/ once, with a backup and a row count check."""

import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from planner import storage
from planner.config import Settings
from tests.fakes import CHAT, OWNER, FakeMessenger

NOW = datetime(2026, 11, 1, 15, 0, tzinfo=ZoneInfo("Europe/Moscow"))


def settings_at(tmp_path, **kw) -> Settings:
    return Settings(_env_file=None, owner_id=OWNER, planner_chat_id=CHAT, bot_token="x",
                    data_dir=str(tmp_path), db_path=str(tmp_path / "planner.db"), **kw)


def legacy_db(path, rows=3) -> None:
    """A planner.db left in WAL mode with rows still in the -wal file, like the live one."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT)")
    conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
    conn.executemany("INSERT INTO items (title) VALUES (?)", [(f"дело {i}",) for i in range(rows)])
    conn.execute("INSERT INTO kv VALUES ('a', 'b')")
    conn.commit()
    conn.close()


def counts(path) -> dict[str, int]:
    conn = sqlite3.connect(path)
    try:
        return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def test_the_owner_layout_is_his_user_folder(tmp_path):
    layout = storage.owner_layout(settings_at(tmp_path))
    assert layout.root == tmp_path / "users" / str(OWNER)
    assert layout.db == str(tmp_path / "users" / str(OWNER) / "planner.db")


def test_setup_mode_keeps_the_old_layout(tmp_path):
    settings = Settings(_env_file=None, bot_token="x", data_dir=str(tmp_path), db_path=str(tmp_path / "planner.db"))
    layout = storage.owner_layout(settings)
    assert layout.root == tmp_path and layout.db == str(tmp_path / "planner.db")


def test_the_move_takes_the_database_and_his_files_with_a_backup(tmp_path):
    legacy_db(tmp_path / "planner.db")
    before = counts(tmp_path / "planner.db")
    (tmp_path / "about.md").write_text("Аня, ИТМО.", encoding="utf-8")
    (tmp_path / "itmo_tokens.json").write_text("{}", encoding="utf-8")
    (tmp_path / "course_site_session.json").write_text("{}", encoding="utf-8")
    (tmp_path / "vault").mkdir()
    (tmp_path / "vault_out").mkdir()
    (tmp_path / "heartbeat").write_text("x", encoding="utf-8")

    layout, problem = storage.prepare_owner(settings_at(tmp_path), now=NOW)

    home = tmp_path / "users" / str(OWNER)
    assert problem is None
    assert layout == storage.owner_layout(settings_at(tmp_path))
    assert not (tmp_path / "planner.db").exists()
    assert not (tmp_path / "planner.db-wal").exists() and not (tmp_path / "planner.db-shm").exists()
    assert counts(home / "planner.db") == before == {"items": 3, "kv": 1}
    for name in ("about.md", "itmo_tokens.json", "course_site_session.json"):
        assert (home / name).exists() and not (tmp_path / name).exists()
    assert (home / "about.md").read_text(encoding="utf-8") == "Аня, ИТМО."
    # the pulling machine's rrsync keys are pinned to data/vault and data/vault_out; the process files are not his
    assert (tmp_path / "vault").is_dir() and (tmp_path / "vault_out").is_dir()
    assert (tmp_path / "heartbeat").exists()
    backups = list((tmp_path / "backups").glob("planner-premove-*.db"))
    assert len(backups) == 1 and counts(backups[0]) == before


def test_a_second_start_moves_nothing(tmp_path):
    legacy_db(tmp_path / "planner.db")
    storage.prepare_owner(settings_at(tmp_path), now=NOW)
    layout, problem = storage.prepare_owner(settings_at(tmp_path), now=NOW)
    assert problem is None and layout.root == tmp_path / "users" / str(OWNER)
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1


def test_a_file_left_behind_by_a_cut_move_follows_on_the_next_start(tmp_path):
    home = tmp_path / "users" / str(OWNER)
    home.mkdir(parents=True)
    legacy_db(home / "planner.db")
    (tmp_path / "about.md").write_text("старый профиль", encoding="utf-8")
    storage.prepare_owner(settings_at(tmp_path), now=NOW)
    assert (home / "about.md").read_text(encoding="utf-8") == "старый профиль"


def test_a_file_already_in_his_folder_is_never_overwritten(tmp_path):
    home = tmp_path / "users" / str(OWNER)
    home.mkdir(parents=True)
    legacy_db(home / "planner.db")
    (home / "about.md").write_text("новый", encoding="utf-8")
    (tmp_path / "about.md").write_text("старый", encoding="utf-8")
    storage.prepare_owner(settings_at(tmp_path), now=NOW)
    assert (home / "about.md").read_text(encoding="utf-8") == "новый"
    assert (tmp_path / "about.md").exists()  # left where it was: the owner decides


def test_two_databases_at_once_keep_the_new_one_and_say_so(tmp_path):
    """A planner.db in both places (a rollback started an old image that made a fresh one): nothing is moved over
    the owner's live base, the owner is told."""
    home = tmp_path / "users" / str(OWNER)
    home.mkdir(parents=True)
    legacy_db(home / "planner.db", rows=5)
    legacy_db(tmp_path / "planner.db", rows=1)
    layout, problem = storage.prepare_owner(settings_at(tmp_path), now=NOW)
    assert layout.root == home
    assert counts(home / "planner.db")["items"] == 5
    assert (tmp_path / "planner.db").exists()
    assert problem is not None and "data/planner.db" in problem
    assert storage.prepare_owner(settings_at(tmp_path), now=NOW)[1] is None  # told once, not on every restart


def test_a_failed_backup_keeps_the_old_layout_and_leaves_no_half_copy(tmp_path, monkeypatch):
    legacy_db(tmp_path / "planner.db")

    def full_disk(src, dest_dir, now):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(storage, "_backup", full_disk)
    layout, problem = storage.prepare_owner(settings_at(tmp_path), now=NOW)
    assert layout == storage.legacy_layout(settings_at(tmp_path))
    assert problem is not None and "база не тронута" in problem
    assert counts(tmp_path / "planner.db") == {"items": 3, "kv": 1}


def test_files_moved_before_a_failure_go_back(tmp_path, monkeypatch):
    legacy_db(tmp_path / "planner.db")
    (tmp_path / "about.md").write_text("профиль", encoding="utf-8")
    (tmp_path / "itmo_tokens.json").write_text("{}", encoding="utf-8")
    real = storage.shutil.move

    def flaky(src, dst):
        if str(src).endswith("itmo_tokens.json"):
            raise PermissionError(src)
        return real(src, dst)

    monkeypatch.setattr(storage.shutil, "move", flaky)
    layout, _ = storage.prepare_owner(settings_at(tmp_path), now=NOW)
    assert layout.root == tmp_path
    assert (tmp_path / "about.md").read_text(encoding="utf-8") == "профиль"
    assert (tmp_path / "planner.db").exists()


def test_a_count_mismatch_puts_everything_back_and_keeps_the_old_layout(tmp_path, monkeypatch):
    legacy_db(tmp_path / "planner.db")
    (tmp_path / "about.md").write_text("профиль", encoding="utf-8")
    real = storage.table_counts
    calls = []

    def flaky(path):
        calls.append(path)
        result = real(path)
        return result if len(calls) == 1 else {**result, "items": 0}

    monkeypatch.setattr(storage, "table_counts", flaky)
    layout, problem = storage.prepare_owner(settings_at(tmp_path), now=NOW)
    assert layout == storage.legacy_layout(settings_at(tmp_path))
    assert problem is not None and "по-старому" in problem
    assert counts(tmp_path / "planner.db") == {"items": 3, "kv": 1}
    assert (tmp_path / "about.md").exists()
    assert not (tmp_path / "users" / str(OWNER) / "planner.db").exists()


def test_no_legacy_database_is_a_fresh_start(tmp_path):
    layout, problem = storage.prepare_owner(settings_at(tmp_path), now=NOW)
    assert problem is None and layout.root == tmp_path / "users" / str(OWNER)
    assert not (tmp_path / "backups").exists()


async def test_the_context_reads_his_files_from_his_folder(tmp_path, db, clock):
    from tests.fakes import make_env

    e = await make_env(db, clock, data_dir=str(tmp_path))
    assert e.ctx.path("about.md") == tmp_path / "users" / str(OWNER) / "about.md"
    assert e.ctx.shared_path(".version") == tmp_path / ".version"
    assert e.ctx.vault.root == tmp_path / "vault"
    assert e.ctx.layout.vault_out == tmp_path / "vault_out"


async def test_the_context_follows_the_layout_it_is_given(tmp_path, clock):
    from planner.context import build_context
    from planner.db import Database
    from tests.fakes import ScriptedLLM

    settings = settings_at(tmp_path)
    layout = storage.legacy_layout(settings)
    database = Database(layout.db)
    await database.connect()
    try:
        ctx = await build_context(settings, tg=FakeMessenger(), llm=ScriptedLLM(database, clock), calendar_port=None,
                                  clock=clock, features=[], db=database, layout=layout)
        assert ctx.path("about.md") == tmp_path / "about.md"
    finally:
        await database.close()
