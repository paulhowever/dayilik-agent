"""The deploy scripts, run for real with stubs on PATH (the way test_offsite_backup.py runs offsite_backup.sh):
every script parses; localbackup.sh writes exactly the names offsite_backup.sh sends and watchdog.sh watches (the two
had hand-made names in their own tests, so a rename in one place broke nothing in CI); watchdog.sh says a stale
heartbeat once, restarts once and says when the bot is back.

watchdog.sh reads file ages with GNU `stat -c` and uses `timeout` and `flock`: those tests run where they are
(tests/gnu_tools.py), and a CI runner without them fails here instead of skipping."""

import gzip
import os
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import gnu_tools

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = sorted((ROOT / "deploy").glob("*.sh"))


@pytest.mark.skipif(not os.environ.get("GITHUB_ACTIONS"), reason="a CI runner only")
def test_a_ci_runner_has_the_gnu_tools_the_deploy_tests_need():
    assert gnu_tools.available(), ("this runner skips the deploy's tests: put GNU coreutils (gnubin) and flock on its "
                                   "PATH, e.g. brew install coreutils flock and the runner's .path")
LINUX_ONLY = gnu_tools.GNU_ONLY
needs_sqlite = pytest.mark.skipif(shutil.which("sqlite3") is None or shutil.which("openssl") is None,
                                  reason="the sqlite3 or openssl command is not installed")

STUBS = {
    # one line per call in $STUB_LOG; docker answers «running» for inspect unless STUB_RUNNING says otherwise
    "restic": '#!/usr/bin/env bash\necho "restic $*" >> "$STUB_LOG"\nexit 0\n',
    "docker": '#!/usr/bin/env bash\necho "docker $*" >> "$STUB_LOG"\n'
              '[ "$1" = inspect ] && echo "${STUB_RUNNING:-true}"\nexit 0\n',
    "curl": '#!/usr/bin/env bash\necho "curl $*" >> "$STUB_LOG"\nexit 0\n',  # no message may go out to Telegram
    "df": '#!/usr/bin/env bash\nprintf "Filesystem 1024-blocks Used Available Capacity Mounted on\\n'
          '/dev/x 100 1 %s 1%% /\\n" "${STUB_FREE_KB:-90000000}"\n',
}


@pytest.fixture
def box(tmp_path):
    if not (ROOT / "deploy" / "lib.sh").exists():  # the Dockerfile's test stage copies planner, scripts, tools, tests
        pytest.skip("deploy/ is not in the test image")
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    for name in ("localbackup.sh", "offsite_backup.sh", "watchdog.sh", "lib.sh"):
        shutil.copy(ROOT / "deploy" / name, repo / "deploy" / name)
    (repo / "data" / "users").mkdir(parents=True)
    (repo / ".env").write_text("BOT_TOKEN=t\nOWNER_ID=1\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in STUBS.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    (tmp_path / "backups").mkdir()
    return SimpleNamespace(repo=repo, bin=bin_dir, backups=tmp_path / "backups", state=tmp_path / "state",
                           log=tmp_path / "stub.log")


def run(box, script, **env):
    # localbackup.sh with DEPLOY_DRY=1 writes nothing (it only says what it would): its runs here are real, and
    # WATCHDOG_DRY=1 keeps lib.sh's tg_send to a printed line.
    dry = {} if script == "localbackup.sh" else {"DEPLOY_DRY": "1"}
    full = {"PATH": f"{box.bin}{os.pathsep}{os.environ['PATH']}", "BACKUP_DIR": str(box.backups),
            "WATCHDOG_STATE": str(box.state), "STUB_LOG": str(box.log), **dry, "WATCHDOG_DRY": "1",
            "OFFSITE_CHECK_DOW": "0", **env}
    proc = subprocess.run(["bash", str(box.repo / "deploy" / script)], env=full, capture_output=True, text=True,
                          timeout=60)
    assert "curl " not in (box.log.read_text() if box.log.exists() else ""), "a real Telegram message was sent"
    return proc


def calls(box) -> list[str]:
    return box.log.read_text().splitlines() if box.log.exists() else []


@pytest.mark.parametrize("script", SCRIPTS, ids=[s.name for s in SCRIPTS])
def test_every_deploy_script_parses(script):
    proc = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr


def make_db(path: Path, rows: int = 3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT)")
        conn.executemany("INSERT INTO items (title) VALUES (?)", [(f"дело {n}",) for n in range(rows)])
    conn.close()


def plant(box, *, owner_about=True, others=("7",), common=True):
    """The bases as the bot keeps them: the owner's in data/users/1, a person's in data/users/7, data/common.db."""
    data = box.repo / "data"
    make_db(data / "users" / "1" / "planner.db", rows=5)
    if owner_about:
        (data / "users" / "1" / "about.md").write_text("профиль\n")
    for uid in others:
        make_db(data / "users" / uid / "planner.db")
    if common:
        make_db(data / "common.db")


def stamp_of(box) -> str:
    (owner,) = box.backups.glob("planner-????-??-??.db.gz")
    return owner.name[len("planner-"):-len(".db.gz")]


@needs_sqlite
def test_the_copies_localbackup_writes_are_exactly_what_offsite_sends(box):
    plant(box)
    proc = run(box, "localbackup.sh")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    day = stamp_of(box)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
    written = {p.name for p in box.backups.iterdir()}
    assert written == {f"planner-{day}.db.gz", f"user-7-{day}.db.gz.enc", f"common-{day}.db.gz", f"about-{day}.md",
                       f"keys-{day}.tar"}

    (box.repo / ".env").write_text("BOT_TOKEN=t\nOWNER_ID=1\nRESTIC_REPOSITORY=s3:x\nRESTIC_PASSWORD=pw\n"
                                   "AWS_ACCESS_KEY_ID=k\nAWS_SECRET_ACCESS_KEY=s\n")
    offsite = run(box, "offsite_backup.sh", DEPLOY_DRY="0")
    assert offsite.returncode == 0, offsite.stdout + offsite.stderr
    backups = [c for c in calls(box) if c.startswith("restic backup")]
    assert all(f"--tag {day}" in b for b in backups) and len(backups) == 2  # the set, and the keys apart
    went = [set(b.split(" -- ", 1)[1].split()) for b in backups]
    assert went == [written - {f"keys-{day}.tar"}, {f"keys-{day}.tar"}]  # every file localbackup made, nothing else
    assert (box.backups / "offsite.ok").exists()  # and the set counts as the newest day's, the owner's base in it


@needs_sqlite
def test_a_copy_is_a_whole_readable_database_with_its_rows(box, tmp_path):
    plant(box)
    assert run(box, "localbackup.sh").returncode == 0
    copy = tmp_path / "restored.db"
    copy.write_bytes(gzip.decompress((box.backups / f"planner-{stamp_of(box)}.db.gz").read_bytes()))
    with sqlite3.connect(copy) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone() == (5,)
    conn.close()
    assert (box.backups / f"about-{stamp_of(box)}.md").read_text() == "профиль\n"
    assert oct((box.backups).stat().st_mode & 0o777) == "0o700"


@needs_sqlite
def test_a_base_that_cannot_be_copied_is_named_and_the_others_still_go(box):
    plant(box)
    (box.repo / "data" / "users" / "7" / "planner.db").write_bytes(b"this is not a database" * 200)
    proc = run(box, "localbackup.sh")
    day = stamp_of(box)
    assert proc.returncode == 1
    assert "backup FAIL: user-7 (copy)" in proc.stdout
    assert "would send: ⚠️ Ночной бэкап: не сохранились user-7" in proc.stdout  # one message for the run
    assert {p.name for p in box.backups.iterdir()} == {f"planner-{day}.db.gz", f"common-{day}.db.gz",
                                                       f"about-{day}.md", f"keys-{day}.tar"}  # his older copies


@needs_sqlite
def test_a_copy_that_fails_its_integrity_check_is_kept_apart_and_offsite_does_not_take_it(box):
    plant(box)
    path = box.repo / "data" / "users" / "7" / "planner.db"
    path.unlink()
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE t (a TEXT, b TEXT)")
        conn.execute("CREATE INDEX t_a ON t (a)")  # its root is page 3
        conn.executemany("INSERT INTO t VALUES (?, ?)", [(f"k{n:05d}", "x" * 100) for n in range(2000)])
    conn.close()
    raw = bytearray(path.read_bytes())
    raw[2 * 4096 + 8:2 * 4096 + 64] = b"\xff" * 56  # the index root page scrambled: the file still copies whole
    path.write_bytes(bytes(raw))
    proc = run(box, "localbackup.sh")
    day = stamp_of(box)
    assert proc.returncode == 1 and "backup FAIL: user-7 integrity_check" in proc.stdout
    assert {p.name for p in box.backups.iterdir()} == {
        f"planner-{day}.db.gz", f"common-{day}.db.gz", f"about-{day}.md", f"user-7-{day}.bad.db.gz.enc",
        f"keys-{day}.tar"}  # a guest's bad copy is sealed too
    (box.repo / ".env").write_text("BOT_TOKEN=t\nOWNER_ID=1\nRESTIC_REPOSITORY=s3:x\nRESTIC_PASSWORD=pw\n")
    run(box, "offsite_backup.sh", DEPLOY_DRY="0")
    backup = next(c for c in calls(box) if c.startswith("restic backup"))
    assert ".bad." not in backup and "user-7" not in backup


@needs_sqlite
def test_rotation_drops_old_copies_but_keeps_offsite_ok_and_the_last_good_copy_of_a_base_that_failed(box):
    plant(box, others=())
    (box.repo / "data" / "common.db").write_bytes(b"broken" * 500)  # common fails today
    old = time.time() - 40 * 86400
    kept_back = {"common-2026-09-01.db.gz", "offsite.ok"}
    for name in ("planner-2026-09-01.db.gz", "about-2026-09-01.md", "common-2026-09-01.db.gz",
                 "common-2026-08-01.db.gz", "offsite.ok"):
        (box.backups / name).write_bytes(b"x")
        os.utime(box.backups / name, (old, old))
    proc = run(box, "localbackup.sh")
    assert proc.returncode == 1
    left = {p.name for p in box.backups.iterdir()}
    assert kept_back <= left  # the clock of the watchdog, and the only good copy of the base that failed
    assert "common-2026-08-01.db.gz" not in left  # an older one of it goes, with the rest of what is past 14 days
    assert "planner-2026-09-01.db.gz" not in left and "about-2026-09-01.md" not in left


@needs_sqlite
def test_every_copy_is_readable_by_its_owner_only(box):
    plant(box)
    old = os.umask(0o022)  # cron's usual one
    try:
        proc = run(box, "localbackup.sh")
    finally:
        os.umask(old)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    modes = {p.name: oct(p.stat().st_mode & 0o777) for p in box.backups.iterdir()}
    assert len(modes) == 5 and set(modes.values()) == {"0o600"}, modes


@needs_sqlite
def test_an_owner_base_in_both_places_is_saved_once_from_the_old_one(box, tmp_path):
    plant(box, others=(), common=False)
    make_db(box.repo / "data" / "planner.db", rows=2)  # the layout before the move to data/users/<id>/
    (box.repo / "data" / "about.md").write_text("старый профиль\n")
    proc = run(box, "localbackup.sh")
    assert proc.returncode == 0, proc.stdout
    day = stamp_of(box)
    copy = tmp_path / "restored.db"
    copy.write_bytes(gzip.decompress((box.backups / f"planner-{day}.db.gz").read_bytes()))
    with sqlite3.connect(copy) as conn:
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone() == (2,)  # the old base, not users/1's five
    conn.close()
    assert (box.backups / f"about-{day}.md").read_text() == "старый профиль\n"


@needs_sqlite
def test_without_an_owner_id_every_base_is_saved_as_a_persons_and_offsite_finds_no_owner_copy(box):
    plant(box)
    (box.repo / ".env").write_text("BOT_TOKEN=t\n")
    proc = run(box, "localbackup.sh")
    assert proc.returncode == 0
    assert "no OWNER_ID" in proc.stdout
    names = {p.name for p in box.backups.iterdir()}
    assert not any(n.startswith("planner-") for n in names) and any(n.startswith("user-1-") for n in names)
    (box.repo / ".env").write_text("BOT_TOKEN=t\nRESTIC_REPOSITORY=s3:x\nRESTIC_PASSWORD=pw\n")
    offsite = run(box, "offsite_backup.sh", DEPLOY_DRY="0")
    assert offsite.returncode == 1 and "no good copy of the owner's base" in offsite.stdout
    assert not (box.backups / "offsite.ok").exists()


# --- a guest's copies sealed with his own key -------------------------------

# The documented command that restores a guest's copy: the tests run it as written.
UNSEAL = "openssl enc -d -aes-256-cbc -pbkdf2 -iter 100000"


def unseal(sealed: Path, key: Path, out: Path) -> None:
    subprocess.run([*UNSEAL.split(), "-pass", f"file:{key}", "-in", str(sealed), "-out", str(out)], check=True,
                   capture_output=True, timeout=30)


def dump(path: Path) -> list[str]:
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        lines = list(conn.iterdump())
    conn.close()
    return lines


@needs_sqlite
def test_a_guest_s_copy_is_sealed_with_his_key_and_the_setup_steps_bring_it_back_whole(box, tmp_path):
    plant(box)
    proc = run(box, "localbackup.sh")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    day = stamp_of(box)
    sealed = box.backups / f"user-7-{day}.db.gz.enc"
    raw = sealed.read_bytes()
    assert raw[:2] != b"\x1f\x8b" and "дело".encode() not in raw  # neither a gzip nor a base to the eye
    assert not (box.repo / "data" / "users" / "1" / "backup.key").exists()  # the owner's copy stays plain
    gzip.decompress((box.backups / f"planner-{day}.db.gz").read_bytes())

    # Restore from a local copy: his key out of the day's keys set, decrypt, gunzip.
    key = tmp_path / "7.key"
    with key.open("wb") as out:
        subprocess.run(["tar", "-xOf", str(box.backups / f"keys-{day}.tar"), "7/backup.key"], stdout=out, check=True)
    assert key.read_bytes() == (box.repo / "data" / "users" / "7" / "backup.key").read_bytes()
    unseal(sealed, key, tmp_path / "7.db.gz")
    (tmp_path / "7.db").write_bytes(gzip.decompress((tmp_path / "7.db.gz").read_bytes()))
    assert dump(tmp_path / "7.db") == dump(box.repo / "data" / "users" / "7" / "planner.db")

    other = tmp_path / "other.key"
    other.write_text("0" * 64 + "\n")
    with pytest.raises(subprocess.CalledProcessError):  # another key opens nothing
        unseal(sealed, other, tmp_path / "x.db.gz")


@needs_sqlite
def test_a_guest_the_bot_made_no_key_for_yet_gets_one_from_the_backup(box):
    plant(box)
    old = os.umask(0o022)
    try:
        assert run(box, "localbackup.sh").returncode == 0
    finally:
        os.umask(old)
    key = box.repo / "data" / "users" / "7" / "backup.key"
    assert re.fullmatch(r"[0-9a-f]{64}\n", key.read_text())
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    first = key.read_text()
    assert run(box, "localbackup.sh").returncode == 0
    assert key.read_text() == first  # made once: the older copies stay readable


@needs_sqlite
def test_a_forgotten_guest_leaves_no_key_and_his_copies_go_with_the_14_days(box):
    plant(box, others=("7", "8"))
    old = time.time() - 40 * 86400
    for name in ("keys-2026-09-01.tar", "user-9-2026-09-01.db.gz.enc"):  # 9 left with /forget long ago
        (box.backups / name).write_bytes(b"x")
        os.utime(box.backups / name, (old, old))
    assert run(box, "localbackup.sh").returncode == 0
    day = stamp_of(box)
    left = {p.name for p in box.backups.iterdir()}
    assert "keys-2026-09-01.tar" not in left and "user-9-2026-09-01.db.gz.enc" not in left
    listed = subprocess.run(["tar", "-tf", str(box.backups / f"keys-{day}.tar")], capture_output=True, text=True,
                            check=True).stdout.split()
    assert sorted(listed) == ["7/backup.key", "8/backup.key"]  # the living guests' keys only, the owner has none


@needs_sqlite
def test_a_guest_restored_with_his_key_keeps_his_older_copies_readable(box, tmp_path):
    plant(box)
    assert run(box, "localbackup.sh").returncode == 0
    day = stamp_of(box)
    old_copy, old_keys = tmp_path / "old.db.gz.enc", tmp_path / "old-keys.tar"  # e.g. a monthly snapshot off the server
    shutil.copy(box.backups / f"user-7-{day}.db.gz.enc", old_copy)
    shutil.copy(box.backups / f"keys-{day}.tar", old_keys)
    folder = box.repo / "data" / "users" / "7"
    base = folder / "planner.db"
    kept = tmp_path / "kept.db"
    shutil.copy(base, kept)
    shutil.rmtree(folder)  # the server lost: restore as documented, the base and his key from the keys set
    folder.mkdir()
    shutil.copy(kept, base)
    with (folder / "backup.key").open("wb") as out:
        subprocess.run(["tar", "-xOf", str(old_keys), "7/backup.key"], stdout=out, check=True)
    (folder / "backup.key").chmod(0o600)
    for f in box.backups.iterdir():
        f.unlink()
    assert run(box, "localbackup.sh").returncode == 0
    key = tmp_path / "now.key"
    with key.open("wb") as out:
        subprocess.run(["tar", "-xOf", str(box.backups / f"keys-{day}.tar"), "7/backup.key"], stdout=out, check=True)
    unseal(old_copy, key, tmp_path / "old.db.gz")  # tonight's keys still open the old copy
    (tmp_path / "old.db").write_bytes(gzip.decompress((tmp_path / "old.db.gz").read_bytes()))
    assert dump(tmp_path / "old.db") == dump(kept)


@needs_sqlite
def test_a_guest_forgotten_while_the_backup_runs_drops_out_of_the_keys_set_and_nothing_fails(box):
    plant(box, others=("7", "8"))
    real = shutil.which("sqlite3")
    # /forget lands while common.db is copied: after 8's copy is sealed, before the keys are packed
    (box.bin / "sqlite3").write_text(
        f'#!/usr/bin/env bash\ncase "$1" in data/common.db) rm -rf data/users/8;; esac\nexec {real} "$@"\n')
    (box.bin / "sqlite3").chmod(0o755)
    proc = run(box, "localbackup.sh")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "FAIL" not in proc.stdout
    day = stamp_of(box)
    listed = subprocess.run(["tar", "-tf", str(box.backups / f"keys-{day}.tar")], capture_output=True, text=True,
                            check=True).stdout.split()
    assert listed == ["7/backup.key"]


@needs_sqlite
def test_without_guests_the_keys_set_is_still_written_empty(box):
    # restic keeps by the newest snapshot: without a fresh (empty) keys set the last guest's key would stay for good
    plant(box, others=())
    assert run(box, "localbackup.sh").returncode == 0
    keys = box.backups / f"keys-{stamp_of(box)}.tar"
    assert subprocess.run(["tar", "-tf", str(keys)], capture_output=True, text=True, check=True).stdout == ""


@needs_sqlite
def test_a_dry_run_of_the_local_backup_says_what_it_would_and_writes_nothing(box):
    plant(box)
    box.backups.rmdir()
    proc = run(box, "localbackup.sh", DEPLOY_DRY="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not box.backups.exists() and not (box.repo / "data" / "users" / "7" / "backup.key").exists()
    out = proc.stdout
    assert re.search(r"would back up \S*users/1/planner.db to planner-\S+\.db\.gz$", out, re.M)
    assert re.search(r"would back up \S*users/7/planner.db to user-7-\S+\.db\.gz\.enc", out)
    assert "would create" in out and "7/backup.key" in out
    assert re.search(r"would pack keys-\S+\.tar: 7/backup\.key", out)


# --- watchdog.sh --------------------------------------------------------------------------------------------------

MESSAGES = {  # what the owner would read, by the start of the line
    "stale": "⚠️ Бот молчит уже", "restart": "🔁 Бот молчит", "back": "✅ Бот снова работает",
    "conflict": "⚠️ Второй экземпляр бота", "backup": "⚠️ Бэкап базы бота не обновлялся",
    "offsite": "⚠️ Офсайт-бэкап не уходил", "disk": "⚠️ На сервере меньше 1 ГБ",
}


def beat(box, age_s: float) -> None:
    path = box.repo / "data" / "heartbeat"
    path.write_text("x")
    when = time.time() - age_s
    os.utime(path, (when, when))


def told(proc) -> list[str]:
    """The messages the owner would get (WATCHDOG_DRY prints «would send: …»), named by MESSAGES."""
    lines = [line[len("would send: "):] for line in proc.stdout.splitlines() if line.startswith("would send: ")]
    return [next((name for name, start in MESSAGES.items() if line.startswith(start)), line) for line in lines]


def fresh_backup(box):
    (box.backups / "planner-2026-11-03.db.gz").write_bytes(b"x")  # as far as the watchdog looks: made just now


@LINUX_ONLY
def test_a_stale_heartbeat_is_one_message_one_restart_and_one_line_when_the_bot_is_back(box):
    fresh_backup(box)
    beat(box, 20 * 60)
    first = run(box, "watchdog.sh")
    assert told(first) == ["stale", "restart"]
    assert "Бот молчит уже 20 мин" in first.stdout and "would run: docker compose restart planner" in first.stdout
    assert (box.state / "down").exists() and (box.state / "restarted").exists()

    again = run(box, "watchdog.sh")  # five minutes later, still down: nothing new, no second restart
    assert told(again) == [] and "would run" not in again.stdout

    beat(box, 5)
    assert told(run(box, "watchdog.sh")) == ["back"]
    assert not (box.state / "down").exists() and not (box.state / "restarted").exists()
    assert told(run(box, "watchdog.sh")) == []  # and the next one is quiet

    beat(box, 20 * 60)  # it can go down again: told again, restarted again
    assert told(run(box, "watchdog.sh")) == ["stale", "restart"]


@LINUX_ONLY
def test_a_heartbeat_stale_for_twelve_minutes_is_told_but_not_restarted_yet(box):
    fresh_backup(box)
    beat(box, 12 * 60)
    proc = run(box, "watchdog.sh")
    assert told(proc) == ["stale"] and "would run" not in proc.stdout
    assert not (box.state / "restarted").exists()


@LINUX_ONLY
@pytest.mark.parametrize(
    ("why", "setup", "env"),
    [
        ("a rollback pins the version", lambda box: (box.repo / "data" / ".pinned").write_text("2026.11.02-1"), {}),
        ("the container is stopped", lambda box: None, {"STUB_RUNNING": "false"}),
    ],
)
def test_no_restart_while_a_rollback_pins_the_version_or_the_container_is_stopped(box, why, setup, env):
    fresh_backup(box)
    beat(box, 20 * 60)
    setup(box)
    proc = run(box, "watchdog.sh", **env)
    assert told(proc) == ["stale"], why  # he is told, nothing is restarted
    assert "would run" not in proc.stdout and not (box.state / "restarted").exists()


@LINUX_ONLY
def test_a_409_conflict_is_told_instead_of_the_silence_and_nothing_is_restarted(box):
    fresh_backup(box)
    beat(box, 20 * 60)
    (box.repo / "data" / "conflict").write_text("x")
    first = run(box, "watchdog.sh")
    assert told(first) == ["conflict"] and "would run" not in first.stdout
    assert told(run(box, "watchdog.sh")) == []
    beat(box, 5)
    (box.repo / "data" / "conflict").unlink()
    assert told(run(box, "watchdog.sh")) == ["back"]  # the recovery line still comes


@LINUX_ONLY
def test_a_missing_local_backup_is_told_once_and_forgotten_when_one_appears(box):
    beat(box, 5)
    assert told(run(box, "watchdog.sh")) == ["backup"]
    assert told(run(box, "watchdog.sh")) == []  # the marker holds: once, not every five minutes
    fresh_backup(box)
    assert told(run(box, "watchdog.sh")) == [] and not (box.state / "backup_old").exists()


@LINUX_ONLY
@needs_sqlite
def test_watchdog_reads_the_name_localbackup_writes(box):
    # The contract: localbackup.sh's planner-<date>.db.gz is the file the watchdog's 36-hour check looks at.
    plant(box)
    beat(box, 5)
    assert run(box, "localbackup.sh").returncode == 0
    assert told(run(box, "watchdog.sh")) == []
    for path in box.backups.glob("planner-*.db.gz"):
        old = time.time() - 40 * 3600
        os.utime(path, (old, old))
    assert told(run(box, "watchdog.sh")) == ["backup"]


@LINUX_ONLY
def test_an_offsite_copy_older_than_eight_days_is_told_once_and_forgotten_when_it_is_fresh(box):
    (box.repo / ".env").write_text("BOT_TOKEN=t\nOWNER_ID=1\nRESTIC_REPOSITORY=s3:x\n")
    beat(box, 5)
    fresh_backup(box)
    stamp = box.backups / "offsite.ok"
    stamp.write_text("")
    old = time.time() - 9 * 86400
    os.utime(stamp, (old, old))
    assert told(run(box, "watchdog.sh")) == ["offsite"]
    assert told(run(box, "watchdog.sh")) == []
    stamp.touch()
    assert told(run(box, "watchdog.sh")) == [] and not (box.state / "offsite_old").exists()


@LINUX_ONLY
def test_no_repository_means_no_offsite_check(box):
    beat(box, 5)
    fresh_backup(box)  # offsite.ok is missing, as it is before the first offsite run, but offsite is off
    assert told(run(box, "watchdog.sh")) == []


@LINUX_ONLY
def test_low_disk_is_told_once_and_forgotten_when_there_is_room(box):
    beat(box, 5)
    fresh_backup(box)
    assert told(run(box, "watchdog.sh", STUB_FREE_KB="500000")) == ["disk"]
    assert told(run(box, "watchdog.sh", STUB_FREE_KB="500000")) == []
    assert told(run(box, "watchdog.sh")) == [] and not (box.state / "disk_low").exists()


@LINUX_ONLY
def test_no_low_disk_message_while_a_deploy_holds_the_lock_and_one_after_it(box, tmp_path):
    import fcntl

    beat(box, 5)
    fresh_backup(box)
    lock = tmp_path / "autoupdate.lock"
    with open(lock, "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        proc = run(box, "watchdog.sh", STUB_FREE_KB="500000", AUTOUPDATE_LOCK=str(lock))
        assert told(proc) == [] and not (box.state / "disk_low").exists()
    assert told(run(box, "watchdog.sh", STUB_FREE_KB="500000", AUTOUPDATE_LOCK=str(lock))) == ["disk"]


@LINUX_ONLY
def test_a_flock_that_fails_for_another_reason_does_not_silence_the_disk_alert(box):
    beat(box, 5)
    fresh_backup(box)
    (box.bin / "flock").write_text("#!/usr/bin/env bash\nexit 127\n")
    (box.bin / "flock").chmod(0o755)
    assert told(run(box, "watchdog.sh", STUB_FREE_KB="500000")) == ["disk"]


def test_autoupdate_keeps_two_old_versions_and_prunes_the_cache_before_the_build():
    text = (ROOT / "deploy" / "autoupdate.sh").read_text()
    assert "\nKEEP=2\n" in text
    prune = text.index("docker builder prune -f --filter until=24h")
    assert text.index("git merge -q --ff-only") < prune < text.index("STEP=tests")


# The incident log data/.incidents: «<time> start|end|once <kind> [text]», one line
# per event, for the weekly line of the bot; the last 500 are kept once it passes 1000.
STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+03:00"


def incidents(box) -> list[str]:
    path = box.repo / "data" / ".incidents"
    lines = path.read_text().splitlines() if path.exists() else []
    for line in lines:
        assert re.match(STAMP + " (start|end|once) [a-z]+", line), line
    return [line.split(" ", 1)[1] for line in lines]


@LINUX_ONLY
def test_a_silence_is_one_start_one_restart_and_one_end_with_its_minutes_in_the_incident_log(box):
    fresh_backup(box)
    beat(box, 20 * 60)
    run(box, "watchdog.sh")
    run(box, "watchdog.sh")  # still down: no new line
    assert incidents(box) == ["start down", "once restart перезапустил"]
    (box.state / "down").write_text(str(int(time.time()) - 25 * 60))
    beat(box, 5)
    run(box, "watchdog.sh")
    assert incidents(box)[2:] == ["end down 25 мин"]
    assert oct((box.repo / "data" / ".incidents").stat().st_mode & 0o777) == "0o644"  # the bot's user reads it


@LINUX_ONLY
def test_a_conflict_and_a_low_disk_each_start_and_end_once(box):
    fresh_backup(box)
    beat(box, 5)
    (box.repo / "data" / "conflict").write_text("x")
    run(box, "watchdog.sh", STUB_FREE_KB="500000")
    run(box, "watchdog.sh", STUB_FREE_KB="500000")
    (box.repo / "data" / "conflict").unlink()
    run(box, "watchdog.sh")
    assert incidents(box) == ["start conflict", "start disk", "end conflict", "end disk"]


@LINUX_ONLY
def test_the_incident_log_keeps_its_last_lines_and_stays_small(box):
    fresh_backup(box)
    beat(box, 5)
    old = [f"2026-11-01T00:00:{i % 60:02d}+03:00 once restart old {i}" for i in range(1000)]
    (box.repo / "data" / ".incidents").write_text("\n".join(old) + "\n")
    run(box, "watchdog.sh", STUB_FREE_KB="500000")
    lines = incidents(box)
    assert len(lines) <= 1000 and lines[-1] == "start disk" and lines[-2] == "once restart old 999"

# The Mini App's own HTTPS name: a caddy service in compose, off
# until WEBAPP_DOMAIN is in .env. The compose file and the Caddyfile are not in the test image (it copies planner,
# scripts, tools, tests), so these skip there like the box tests do.
COMPOSE = ROOT / "docker-compose.yml"
CADDYFILE = ROOT / "deploy" / "Caddyfile"
needs_compose = pytest.mark.skipif(not COMPOSE.exists() or not CADDYFILE.exists(),
                                   reason="docker-compose.yml or deploy/Caddyfile is not in the test image")


def compose() -> dict:
    import yaml  # via caldav (calendaring-config); no new dependency

    return yaml.safe_load(COMPOSE.read_text())


def caddy_lines() -> list[str]:
    return [line.split("#", 1)[0].strip() for line in CADDYFILE.read_text().splitlines()]


@needs_compose
def test_caddy_is_a_profile_service_with_a_pinned_image_its_limits_and_named_volumes():
    spec = compose()
    caddy = spec["services"]["caddy"]
    assert caddy["profiles"] == ["caddy"]  # «docker compose up -d» without the profile never starts it
    assert re.fullmatch(r"caddy:\d+\.\d+\.\d+(-alpine)?", caddy["image"]), caddy["image"]
    assert sorted(caddy["ports"]) == ["443:443", "80:80"]
    assert caddy["mem_limit"] == "128m" and caddy["restart"] == "unless-stopped"
    assert caddy["logging"]["driver"] == "journald"
    mounts = {v.split(":")[1]: v.split(":")[0] for v in caddy["volumes"]}
    # named volumes: a recreated container keeps its certificate instead of asking Let's Encrypt again
    for path in ("/data", "/config"):
        assert mounts[path] in spec["volumes"], f"{path} is not on a named volume"
    assert mounts["/etc/caddy/Caddyfile"] == "./deploy/Caddyfile"
    # the other services run as they did: none of them waits on a profile
    assert all("profiles" not in s for name, s in spec["services"].items() if name != "caddy")


@needs_compose
def test_the_caddyfile_names_the_site_from_the_env_proxies_to_the_bot_and_keeps_no_access_log():
    lines = caddy_lines()
    assert "{$WEBAPP_DOMAIN} {" in lines
    assert "encode gzip" in lines
    port = compose()["services"]["planner"]["environment"]["WEBAPP_PORT"]
    assert f"reverse_proxy planner:{port}" in lines
    assert not [line for line in lines if re.match(r"log\b", line)], "no access log: the app keeps none either"
    assert compose()["services"]["caddy"]["environment"]["WEBAPP_DOMAIN"] == "${WEBAPP_DOMAIN:-}"


needs_deploy = pytest.mark.skipif(not (ROOT / "deploy" / "lib.sh").exists(), reason="deploy/ is not in the test image")


@needs_deploy
@pytest.mark.parametrize("env, profiles", [
    ("BOT_TOKEN=t\n", ""),
    ("BOT_TOKEN=t\nWEBAPP_DOMAIN=\n", ""),
    ("BOT_TOKEN=t\nWEBAPP_DOMAIN=planner.example.org\n", "caddy"),
], ids=["no line", "empty", "set"])
def test_the_deploy_turns_caddy_on_only_with_a_webapp_domain(tmp_path, env, profiles):
    (tmp_path / ".env").write_text(env)
    script = f'set -euo pipefail; . "{ROOT}/deploy/lib.sh"; compose_profiles; echo "[${{COMPOSE_PROFILES:-}}]"'
    proc = subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path, env={"PATH": os.environ["PATH"]}, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == f"[{profiles}]"


@needs_deploy
def test_autoupdate_sets_the_profiles_before_compose_builds_and_starts():
    text = (ROOT / "deploy" / "autoupdate.sh").read_text()
    assert "\ncompose_profiles\n" in text
    assert text.index("\ncompose_profiles\n") < text.index("docker compose build")
