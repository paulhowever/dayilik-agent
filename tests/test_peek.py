"""deploy/peek.sh, run for real on a copy of the repo: no reason or no query is a
refusal and no row; a look is exactly one row in his access_log, then the query read-only; a write, a dot-command or
an ATTACH is refused and changes nothing; DEPLOY_DRY=1 only prints."""

import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
UID = 5550001
pytestmark = pytest.mark.skipif(shutil.which("sqlite3") is None, reason="the sqlite3 command is not installed")


@pytest.fixture
def box(tmp_path):
    if not (ROOT / "deploy" / "peek.sh").exists():  # the Dockerfile's test stage has no deploy/
        pytest.skip("deploy/ is not in the test image")
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    shutil.copy(ROOT / "deploy" / "peek.sh", repo / "deploy" / "peek.sh")
    db = repo / "data" / "users" / str(UID) / "planner.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as conn:
        conn.executescript((ROOT / "planner" / "schema.sql").read_text(encoding="utf-8"))
        conn.execute("INSERT INTO settings (key, value) VALUES ('morning_time', '\"09:15\"')")
    return SimpleNamespace(repo=repo, db=db, outside=tmp_path / "outside.txt")


def peek(box, *args: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(box.repo / "deploy" / "peek.sh"), *args], capture_output=True, text=True,
                          env={"PATH": os.environ["PATH"], **env}, timeout=30)


def rows(box) -> list[tuple]:
    with sqlite3.connect(box.db) as conn:
        return conn.execute("SELECT who, what, why, ticket, told FROM access_log").fetchall()


def settings(box) -> list[tuple]:
    with sqlite3.connect(box.db) as conn:
        return conn.execute("SELECT key, value FROM settings").fetchall()


@pytest.mark.parametrize("args", [
    (str(UID),), (str(UID), "", "--", "SELECT 1"), (str(UID), "  ", "--", "SELECT 1"),
    (str(UID), "утро не пришло"), (str(UID), "утро не пришло", "--", ""),
    ("12ab", "утро не пришло", "--", "SELECT 1"), (str(UID), "утро не пришло", "x1", "--", "SELECT 1"),
    (str(UID), "две\nстроки", "--", "SELECT 1"), ("777", "утро не пришло", "--", "SELECT 1"),
], ids=["no-reason", "empty-reason", "blank-reason", "no-query", "empty-query", "bad-uid", "bad-ticket",
        "two-lines", "no-base"])
def test_without_a_reason_or_a_query_it_refuses_and_logs_nothing(box, args):
    proc = peek(box, *args)
    assert proc.returncode == 2 and proc.stderr.startswith("peek: ")
    assert rows(box) == []


def test_a_look_is_one_row_then_the_query_read_only(box):
    proc = peek(box, str(UID), "утро не пришло, it's", "12", "--", "SELECT key FROM settings")
    assert proc.returncode == 0, proc.stderr
    assert "morning_time" in proc.stdout
    assert rows(box) == [("maintainer", "base", "утро не пришло, it's", 12, 0)]
    with sqlite3.connect(box.db) as conn:
        (at,) = conn.execute("SELECT at FROM access_log").fetchone()
    assert at[10] == "T" and at.endswith("+03:00")  # the bot's own isoformat shape: the 90-day window compares it


def test_the_owner_marks_himself(box):
    assert peek(box, str(UID), "смотрю сам", "--", "SELECT 1", PEEK_WHO="owner").returncode == 0
    assert rows(box) == [("owner", "base", "смотрю сам", None, 0)]
    assert peek(box, str(UID), "смотрю сам", "--", "SELECT 1", PEEK_WHO="root").returncode == 2


@pytest.mark.parametrize("sql", [
    "DELETE FROM settings", "UPDATE settings SET value = 'x'", "INSERT INTO settings (key, value) VALUES ('a', 'b')",
    "DROP TABLE settings", "SELECT 1; DELETE FROM settings",
])
def test_a_write_is_refused_and_changes_nothing(box, sql):
    before = settings(box)
    proc = peek(box, str(UID), "проверка записи", "--", sql)
    assert proc.returncode != 0
    assert settings(box) == before
    assert len(rows(box)) == 1  # the attempt is still his row


@pytest.mark.parametrize("sql", [".shell touch {out}", "  .output {out}", "ATTACH '{out}' AS x",
                                 "SELECT 1;\n.shell touch {out}", "SELECT writefile('{out}', 'x')"])
def test_dot_commands_and_attach_are_refused(box, sql):
    proc = peek(box, str(UID), "проверка", "--", sql.format(out=box.outside))
    assert proc.returncode != 0
    assert not box.outside.exists()


def test_dry_run_prints_and_writes_nothing(box):
    proc = peek(box, str(UID), "утро не пришло", "--", "SELECT 1", DEPLOY_DRY="1")
    assert proc.returncode == 0
    assert "would log: INSERT INTO access_log" in proc.stdout and "would run read-only" in proc.stdout
    assert rows(box) == []


def test_a_quote_in_the_reason_is_text_not_sql(box):
    before = settings(box)
    why = "x', 'base', 'y', NULL); DELETE FROM settings; --"
    assert peek(box, str(UID), why, "--", "SELECT 1").returncode == 0
    assert rows(box) == [("maintainer", "base", why, None, 0)] and settings(box) == before
