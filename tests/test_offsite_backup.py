"""deploy/offsite_backup.sh with a stub restic on PATH, in a copy of the repo layout: which files go, secrets only
through the environment, offsite.ok only after a good run, nothing without RESTIC_REPOSITORY, the Sunday check."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SECRETS = {"RESTIC_PASSWORD": "pw-s3cret", "AWS_ACCESS_KEY_ID": "key-id-s3cret",
           "AWS_SECRET_ACCESS_KEY": "key-s3cret"}
REPO = "s3:https://s3.example.com/bucket/dayilik"

# Logs every call: argv on one line, then the four variables restic reads. STUB_FAIL=<subcommand> fails that one.
RESTIC_STUB = """#!/usr/bin/env bash
{ echo "ARGV $*"
  echo "ENV RESTIC_REPOSITORY=${RESTIC_REPOSITORY:-} RESTIC_PASSWORD=${RESTIC_PASSWORD:-}\
 AWS_ACCESS_KEY_ID=${AWS_ACCESS_KEY_ID:-} AWS_SECRET_ACCESS_KEY=${AWS_SECRET_ACCESS_KEY:-}"; } >> "$STUB_LOG"
[ "$1" = "${STUB_FAIL:-}" ] && exit 1
exit 0
"""

# The script reads the weekday of the check with `date +%u`. A fixed clock: that format answers STUB_TODAY_DOW (1-7),
# every other call is the real date.
DATE_STUB = """#!/usr/bin/env bash
if [ "$1" = "+%u" ]; then echo "${STUB_TODAY_DOW:?}"; exit 0; fi
exec /bin/date "$@"
"""
WEDNESDAY, SUNDAY = "3", "7"


@pytest.fixture
def box(tmp_path):
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    for name in ("offsite_backup.sh", "lib.sh"):
        shutil.copy(ROOT / "deploy" / name, repo / "deploy" / name)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("restic", RESTIC_STUB), ("date", DATE_STUB)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    backups = tmp_path / "backups"
    backups.mkdir()
    return repo, bin_dir, backups, tmp_path / "stub.log"


def _env_file(repo, **values):
    (repo / ".env").write_text("".join(f"{k}={v}\n" for k, v in values.items()))


def _restic_env(repo, **extra):
    _env_file(repo, BOT_TOKEN="t", OWNER_ID="1", RESTIC_REPOSITORY=REPO, **SECRETS, **extra)


def _copies(backups, *names):
    for name in names:
        (backups / name).write_bytes(b"x")


def _run(box, **env):
    repo, bin_dir, backups, log = box
    full = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "BACKUP_DIR": str(backups), "STUB_LOG": str(log),
            "STUB_TODAY_DOW": WEDNESDAY, **env}
    proc = subprocess.run(["bash", str(repo / "deploy" / "offsite_backup.sh")], env=full, capture_output=True,
                          text=True, timeout=30)
    calls = log.read_text().splitlines() if log.exists() else []
    return proc, calls


def _argv(calls):
    return [c[len("ARGV "):] for c in calls if c.startswith("ARGV ")]


DAY = ("planner-2026-11-02.db.gz", "planner-2026-11-03.db.gz", "user-7-2026-11-03.db.gz",
       "common-2026-11-03.db.gz", "about-2026-11-03.md", "about-2026-11-02.md")


def test_backs_up_the_newest_good_set_tagged_with_its_day(box):
    repo, _, backups, _ = box
    _restic_env(repo)
    _copies(backups, *DAY)
    proc, calls = _run(box)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    backup = next(a for a in _argv(calls) if a.startswith("backup"))
    assert "--tag 2026-11-03" in backup
    went = set(backup.split(" -- ", 1)[1].split())
    assert went == {"planner-2026-11-03.db.gz", "user-7-2026-11-03.db.gz", "common-2026-11-03.db.gz",
                    "about-2026-11-03.md"}
    assert "--host dayilik " in backup
    forget = next(a for a in _argv(calls) if a.startswith("forget"))
    for flag in ("--host dayilik ", "--keep-daily 7", "--keep-weekly 4", "--keep-monthly 6", "--group-by host"):
        assert flag in forget
    assert any(a.startswith("prune") for a in _argv(calls))
    assert not any(a.startswith("backup") and "dayilik-keys" in a for a in _argv(calls))  # no keys set that day
    assert any(a.startswith("forget") and "dayilik-keys" in a for a in _argv(calls))  # old keys still expire
    assert (backups / "offsite.ok").exists()
    assert not any(a.startswith("check") for a in _argv(calls))


def test_secrets_go_through_the_environment_never_argv(box):
    repo, _, backups, _ = box
    _restic_env(repo)
    _copies(backups, *DAY)
    proc, calls = _run(box)
    assert proc.returncode == 0
    for secret in SECRETS.values():
        assert not any(secret in a for a in _argv(calls))
        assert secret not in proc.stdout + proc.stderr
    envs = [c for c in calls if c.startswith("ENV ")]
    assert envs and all(f"{k}={v}" in e for e in envs for k, v in SECRETS.items())
    assert all(f"RESTIC_REPOSITORY={REPO}" in e for e in envs)


def test_failed_backup_leaves_offsite_ok_alone(box):
    repo, _, backups, _ = box
    _restic_env(repo)
    _copies(backups, *DAY)
    proc, calls = _run(box, STUB_FAIL="backup")
    assert proc.returncode == 1
    assert not (backups / "offsite.ok").exists()
    assert not any(a.startswith("forget") for a in _argv(calls))


def test_owner_base_older_than_newest_day_is_sent_but_fails(box):
    repo, _, backups, _ = box
    _restic_env(repo)
    _copies(backups, "planner-2026-11-02.db.gz", "user-7-2026-11-02.db.gz", "planner-2026-11-03.bad.db.gz",
            "user-7-2026-11-03.db.gz")
    proc, calls = _run(box)
    assert proc.returncode == 1
    backup = next(a for a in _argv(calls) if a.startswith("backup"))
    assert "--tag 2026-11-02" in backup and "user-7-2026-11-03.db.gz" not in backup
    assert not (backups / "offsite.ok").exists()


def test_no_owner_copy_fails_without_restic(box):
    repo, _, backups, _ = box
    _restic_env(repo)
    _copies(backups, "user-7-2026-11-03.db.gz")
    proc, calls = _run(box)
    assert proc.returncode == 1
    assert calls == []


def test_missing_restic_password_fails(box):
    repo, _, backups, _ = box
    _env_file(repo, RESTIC_REPOSITORY=REPO)
    _copies(backups, *DAY)
    proc, calls = _run(box)
    assert proc.returncode == 1 and calls == []
    assert not (backups / "offsite.ok").exists()


def test_check_runs_on_the_check_day_and_gates_offsite_ok(box):
    repo, _, backups, _ = box
    _restic_env(repo)
    _copies(backups, *DAY)
    proc, calls = _run(box, OFFSITE_CHECK_DOW=WEDNESDAY)  # today, by the stub clock, is a Wednesday
    assert proc.returncode == 0
    assert any(a.startswith("check") for a in _argv(calls))
    assert (backups / "offsite.ok").exists()

    (backups / "offsite.ok").unlink()
    proc, _ = _run(box, OFFSITE_CHECK_DOW=WEDNESDAY, STUB_FAIL="check")
    assert proc.returncode == 1
    assert not (backups / "offsite.ok").exists()


@pytest.mark.parametrize(("today", "checked"), [(SUNDAY, True), (WEDNESDAY, False)])
def test_the_check_is_on_sundays_unless_told_otherwise(box, today, checked):
    repo, _, backups, _ = box
    _restic_env(repo)
    _copies(backups, *DAY)
    proc, calls = _run(box, STUB_TODAY_DOW=today)  # no OFFSITE_CHECK_DOW: the script's own default
    assert proc.returncode == 0
    assert any(a.startswith("check") for a in _argv(calls)) is checked


def test_dry_run_prints_the_set_and_calls_nothing(box):
    repo, _, backups, _ = box
    _restic_env(repo)
    _copies(backups, *DAY)
    proc, calls = _run(box, DEPLOY_DRY="1")
    assert proc.returncode == 0
    assert "planner-2026-11-03.db.gz" in proc.stdout and "2026-11-03" in proc.stdout
    assert calls == []
    assert not (backups / "offsite.ok").exists()


def test_without_restic_repository_skips(box):
    """The old Telegram path is gone: a leftover BACKUP_PASSPHRASE sends nothing."""
    repo, _, backups, _ = box
    _env_file(repo, BOT_TOKEN="t", OWNER_ID="1", BACKUP_PASSPHRASE="pp")
    _copies(backups, *DAY)
    proc, calls = _run(box)
    assert proc.returncode == 0 and calls == []
    assert "skipped" in proc.stdout
    assert not (backups / "offsite.ok").exists()


# A guest's copy is sealed with his own key; the keys of the day go as their own
# snapshot under --host dayilik-keys, kept 14 days, so a key that left with /forget is gone from the repository too.
SEALED = ("planner-2026-11-03.db.gz", "user-7-2026-11-03.db.gz.enc", "common-2026-11-03.db.gz",
          "about-2026-11-03.md", "keys-2026-11-03.tar",
          "keys-2026-11-02.tar", "user-7-2026-11-02.db.gz.enc")


def test_a_guest_s_sealed_copy_goes_with_the_set_and_the_keys_go_apart_for_14_days(box):
    repo, _, backups, _ = box
    _restic_env(repo)
    _copies(backups, *SEALED)
    proc, calls = _run(box)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    argv = _argv(calls)
    main, keys = (next(a for a in argv if a.startswith("backup") and f"--host {h} " in a)
                  for h in ("dayilik", "dayilik-keys"))
    assert set(main.split(" -- ", 1)[1].split()) == {"planner-2026-11-03.db.gz", "user-7-2026-11-03.db.gz.enc",
                                                     "common-2026-11-03.db.gz", "about-2026-11-03.md"}
    assert keys.split(" -- ", 1)[1].split() == ["keys-2026-11-03.tar"] and "--tag 2026-11-03" in keys
    forgets = [a for a in argv if a.startswith("forget")]
    (kf,) = [a for a in forgets if "--host dayilik-keys" in a]
    assert "--keep-within 14d" in kf and "--keep-monthly" not in kf and "--keep-weekly" not in kf
    (mf,) = [a for a in forgets if "--host dayilik " in a]
    assert "--keep-monthly 6" in mf  # the owner's policy, as before, on the set alone
    prune = next(a for a in argv if a.startswith("prune"))
    assert "--max-unused 0" in prune  # a forgotten key's bytes do not linger in a half-used pack
    assert argv.index(prune) > max(argv.index(f) for f in forgets)
    assert (backups / "offsite.ok").exists()


def test_sealed_copies_without_the_day_s_keys_do_not_count_as_a_backup(box):
    repo, _, backups, _ = box
    _restic_env(repo)
    _copies(backups, *(n for n in SEALED if n != "keys-2026-11-03.tar"))
    proc, calls = _run(box)
    assert proc.returncode == 1
    assert "keys-2026-11-03.tar" in proc.stdout
    assert not (backups / "offsite.ok").exists()


def test_a_failed_forget_of_the_set_still_expires_the_keys(box):
    repo, bin_dir, backups, _ = box
    _restic_env(repo)
    _copies(backups, *SEALED)
    stub = (bin_dir / "restic").read_text().replace(
        '[ "$1" = "${STUB_FAIL:-}" ] && exit 1',
        '[ "$1" = "${STUB_FAIL:-}" ] && exit 1\n'
        'case "$*" in "forget -q --host dayilik "*) exit 1;; esac')
    (bin_dir / "restic").write_text(stub)
    proc, calls = _run(box)
    assert proc.returncode == 1
    argv = _argv(calls)
    assert any(a.startswith("forget") and "dayilik-keys" in a for a in argv)
    assert any(a.startswith("prune") for a in argv)
    assert (backups / "offsite.ok").exists()  # the snapshot is there: only old ones stay longer


def test_keys_that_fail_to_go_leave_offsite_ok_alone(box):
    repo, bin_dir, backups, _ = box
    _restic_env(repo)
    _copies(backups, *SEALED)
    stub = (bin_dir / "restic").read_text().replace(
        '[ "$1" = "${STUB_FAIL:-}" ] && exit 1',
        '[ "$1" = "${STUB_FAIL:-}" ] && exit 1\n'
        'case "$*" in backup*dayilik-keys*) exit 1;; esac')
    (bin_dir / "restic").write_text(stub)
    proc, _ = _run(box)
    assert proc.returncode == 1
    assert "keys" in proc.stdout
    assert not (backups / "offsite.ok").exists()


def test_dry_run_names_the_keys_set_too(box):
    repo, _, backups, _ = box
    _restic_env(repo)
    _copies(backups, *SEALED)
    proc, calls = _run(box, DEPLOY_DRY="1")
    assert proc.returncode == 0 and calls == []
    assert "user-7-2026-11-03.db.gz.enc" in proc.stdout
    assert "keys-2026-11-03.tar" in proc.stdout and "dayilik-keys" in proc.stdout
