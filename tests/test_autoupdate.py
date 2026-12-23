"""deploy/autoupdate.sh, the once-a-day deploy: the window, «--now», the owner's list of changes from the commits'
«Владельцу:» lines, and the CI gate (with a token, no answer from GitHub waits instead of testing on the server).

The helpers of deploy/lib.sh run anywhere; the whole script needs GNU stat, timeout and flock: those tests run where
they are (tests/gnu_tools.py). Docker and curl are stubs: nothing is built and no message goes out."""

import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from tests.gnu_tools import GNU_ONLY

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / "deploy" / "lib.sh"

LINUX_ONLY = GNU_ONLY
needs_deploy = pytest.mark.skipif(not LIB.exists(), reason="deploy/ is not in the test image")
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
pytestmark = needs_deploy


def lib(snippet: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f'. "{LIB}"; {snippet}'], cwd=cwd, capture_output=True, text=True,
                          timeout=30)


@pytest.mark.parametrize(("now", "spec", "inside"), [
    ("03:10", "03:10-03:50", True),
    ("03:49", "03:10-03:50", True),
    ("03:50", "03:10-03:50", False),  # the end is not inside: a run at the end is the night's last word
    ("03:09", "03:10-03:50", False),
    ("14:00", "03:10-03:50", False),
    ("23:50", "23:30-01:00", True),  # across midnight
    ("00:30", "23:30-01:00", True),
    ("01:00", "23:30-01:00", False),
    ("12:00", "23:30-01:00", False),
])
def test_the_window_is_hh_mm_to_hh_mm_in_one_day_or_across_midnight(now, spec, inside):
    assert lib(f'in_window {now} {spec}').returncode == (0 if inside else 1)


@pytest.mark.parametrize("spec", ["", "3:10-3:50", "03:10", "утром", "03:10-03:50-06:00", "25:00-26:00x"])
def test_a_window_that_is_not_hh_mm_hh_mm_is_told_apart_from_outside(spec):
    assert lib(f'in_window 03:30 "{spec}"').returncode == 2


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True,
                          timeout=30).stdout.strip()


def commit(repo: Path, message: str, name: str | None = None) -> str:
    path = repo / (name or f"f{len(list(repo.glob('f*')))}")
    path.write_text(message)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@needs_git
def test_the_owner_hears_each_owner_line_in_order_and_the_rest_is_a_count(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    base = commit(repo, "start")
    commit(repo, "parse: slang days\n\nThe model's date stays.\n\nВладельцу: «седня» и «щас» теперь значат сегодня")
    commit(repo, "tests: one more case")
    commit(repo, "refactor: one scorer\n\nВладельцу: -")  # said on purpose: nothing he will see
    commit(repo, "board: retry\r\n\r\nВладельцу:   доска сама повторяет упавшую правку   \r\n")
    found = lib(f"owner_changes {base} HEAD", cwd=repo)
    assert found.returncode == 0, found.stderr
    assert found.stdout.splitlines() == [
        "- «седня» и «щас» теперь значат сегодня",
        "- доска сама повторяет упавшую правку",
        "tech 2",
    ]


@needs_git
def test_nothing_between_two_deploys_is_zero_changes(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    head = commit(repo, "start")
    assert lib(f"owner_changes {head} {head}", cwd=repo).stdout.splitlines() == ["tech 0"]


# --- the whole script ---------------------------------------------------------------------------------------------

STUBS = {
    # docker: one line per call; «inspect» answers nothing (no running image to compare with), «images» one old tag;
    # «compose up» is the bot coming up: two seconds later it writes data/heartbeat, unless STUB_NO_HEARTBEAT (it never
    # reaches Telegram)
    "docker": '#!/usr/bin/env bash\necho "docker $*" >> "$STUB_LOG"\n'
              '[ "$1" = images ] && echo 2026.11.06-1\n'
              # the bot's container runs the image «latest» is, unless STUB_BOT_IMAGE (compose never recreated it)
              '[ "$*" = "image inspect -f {{.Id}} dayilik-planner:latest" ] && echo sha256:new\n'
              '[ "$*" = "inspect -f {{.Image}} planner-bot" ] && echo "${STUB_BOT_IMAGE:-sha256:new}"\n'
              # STUB_UP_FAIL: the deploy's «compose up» fails the way a caddy on busy ports does; «caddy»:
              # the bot itself came up (its heartbeat comes); the rollback's «up … planner» still works
              'if [ "$*" = "compose up -d --no-build" ] && [ -n "${STUB_UP_FAIL:-}" ]; then\n'
              '    [ "$STUB_UP_FAIL" = caddy ] && { (sleep 2; touch data/heartbeat) 9>&- >/dev/null 2>&1 & }\n'
              '    echo "Error response from daemon: Bind for 0.0.0.0:80 failed: port is already allocated" >&2\n'
              '    exit 1\nfi\n'
              'if [ "$1 $2" = "compose up" ] && [ -z "${STUB_NO_HEARTBEAT:-}" ]; then\n'
              '    (sleep 2; touch data/heartbeat) 9>&- >/dev/null 2>&1 &\nfi\n'
              'exit "${STUB_DOCKER_RC:-0}"\n',
    # curl: the GitHub API answers $STUB_CI_JSON (or fails without it); Telegram must never be called (DEPLOY_DRY)
    # (a run's jobs: $STUB_JOBS_JSON)
    "curl": '#!/usr/bin/env bash\necho "curl $*" >> "$STUB_LOG"\n'
            'case "$*" in *"/jobs"*)\n'
            '    [ -n "${STUB_JOBS_JSON:-}" ] && { echo "$STUB_JOBS_JSON"; exit 0; }; exit 22 ;;\nesac\n'
            'if [ -n "${STUB_CI_JSON:-}" ]; then echo "$STUB_CI_JSON"; exit 0; fi\nexit 22\n',
    "df": '#!/usr/bin/env bash\nprintf "Filesystem 1024-blocks Used Available Capacity Mounted on\\n'
          '/dev/x 100 1 90000000 1%% /\\n"\n',
}
GREEN = '{"workflow_runs":[{"name":"ci","status":"completed","conclusion":"success"}]}'
NO_RUN = '{"workflow_runs":[]}'
RED = '{"workflow_runs":[{"id":7,"name":"ci","status":"completed","conclusion":"failure"}]}'
# GitHub never started it: the run is «failure», its jobs never got a runner and have no steps
UNSTARTED_JOBS = ('{"jobs":[{"name":"checks","conclusion":"failure","steps":[]},'
                  '{"name":"e2e","conclusion":"failure","steps":[]}]}')
RAN_JOBS = ('{"jobs":[{"name":"checks","conclusion":"failure","steps":[{"name":"pytest","conclusion":"failure"}]},'
            '{"name":"e2e","conclusion":"failure","steps":[]}]}')


def window(inside: bool) -> str:
    """A DEPLOY_WINDOW that holds the current Moscow minute, or one that is far from it."""
    now = datetime.now(ZoneInfo("Europe/Moscow"))
    start = now - timedelta(minutes=30) if inside else now + timedelta(hours=3)
    return f"{start:%H:%M}-{start + timedelta(hours=1):%H:%M}"


@pytest.fixture
def server(tmp_path):
    """origin (bare) with one commit; the server's checkout runs it (data/.deployed_sha)."""
    work = tmp_path / "work"
    (work / "deploy").mkdir(parents=True)
    git(work, "init", "-q", "-b", "main")
    for name in ("autoupdate.sh", "lib.sh", "rollback.sh", "check_trailers.sh"):
        shutil.copy(ROOT / "deploy" / name, work / "deploy" / name)
    (work / ".gitignore").write_text("data/\n.env\n")
    first = commit(work, "start")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(origin)], check=True, timeout=30)
    srv = tmp_path / "srv"
    subprocess.run(["git", "clone", "-q", str(origin), str(srv)], check=True, timeout=30)
    (srv / "data").mkdir()
    (srv / "data" / ".deployed_sha").write_text(first + "\n")
    (srv / "data" / ".version").write_text(f"2026.11.06-1 {first[:7]} start\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in STUBS.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    git(work, "remote", "add", "origin", str(origin))

    def push(message: str, name: str | None = None) -> str:
        if name:
            (work / name).parent.mkdir(parents=True, exist_ok=True)
        sha = commit(work, message, name)
        git(work, "push", "-q", "origin", "main")
        return sha

    def env(text: str) -> None:
        (srv / ".env").write_text("BOT_TOKEN=t\nOWNER_ID=1\n" + text)

    env(f"DEPLOY_WINDOW={window(True)}\n")
    return SimpleNamespace(srv=srv, bin=bin_dir, log=tmp_path / "stub.log", push=push, env=env, first=first)


def run(server, *args: str, **extra) -> subprocess.CompletedProcess:
    full = {"PATH": f"{server.bin}{os.pathsep}{os.environ['PATH']}", "STUB_LOG": str(server.log),
            "DEPLOY_DRY": "1", "HOME": os.environ.get("HOME", "/tmp"), "DEPLOY_HEALTH_WAIT": "6",
            "DEPLOY_HEALTH_POLL": "1", **extra}
    proc = subprocess.run(["bash", str(server.srv / "deploy" / "autoupdate.sh"), *args], env=full,
                          capture_output=True, text=True, timeout=120)
    assert "api.telegram.org" not in (server.log.read_text() if server.log.exists() else "")
    return proc


def docker_calls(server) -> list[str]:
    return [line for line in (server.log.read_text().splitlines() if server.log.exists() else [])
            if line.startswith("docker ")]


def data(server, name: str) -> Path:
    return server.srv / "data" / name


@needs_git
@LINUX_ONLY
def test_outside_the_window_nothing_is_fetched_or_built(server):
    server.env(f"DEPLOY_WINDOW={window(False)}\n")
    server.push("parse: x\n\nВладельцу: новое")
    proc = run(server)
    assert proc.returncode == 0, proc.stderr
    assert docker_calls(server) == []
    assert git(server.srv, "rev-parse", "origin/main") == server.first  # no fetch either
    assert not data(server, ".changes_pending").exists()


@needs_git
@LINUX_ONLY
def test_inside_the_window_the_tip_is_deployed_and_the_owner_lines_wait_for_the_bot(server):
    server.push("parse: slang\n\nВладельцу: «седня» теперь значит сегодня")
    server.push("tests: more")
    tip = server.push("board: retry\n\nВладельцу: доска сама повторяет упавшую правку")
    proc = run(server)  # no token: ruff and the tests run here, in the image
    assert proc.returncode == 0, proc.stderr
    assert any("--target test" in c and "--progress=plain" in c for c in docker_calls(server))
    assert any(c.startswith("docker compose up -d") for c in docker_calls(server))
    assert data(server, ".deployed_sha").read_text().strip() == tip
    lines = data(server, ".changes_pending").read_text().splitlines()
    assert lines[0].startswith("version ")
    assert lines[1:] == ["- «седня» теперь значит сегодня", "- доска сама повторяет упавшую правку", "tech 1"]
    assert oct(data(server, ".changes_pending").stat().st_mode & 0o777) == "0o644"  # the bot's user reads it


@needs_git
@LINUX_ONLY
def test_with_a_token_and_no_answer_from_github_the_night_waits_and_the_morning_hears_it_once(server):
    server.env(f"DEPLOY_WINDOW={window(True)}\nGITHUB_CI_TOKEN=x\nGITHUB_REPO=owner/name\n")
    server.push("parse: x\n\nВладельцу: новое")
    proc = run(server, STUB_CI_JSON=NO_RUN)
    assert proc.returncode == 0, proc.stderr
    assert docker_calls(server) == []  # no tests on the server
    assert data(server, ".deploy_waiting").exists()
    server.env(f"DEPLOY_WINDOW={window(False)}\nGITHUB_CI_TOKEN=x\nGITHUB_REPO=owner/name\n")  # the window is over
    first = run(server)
    assert "would send (silent): 🌙 Ночной выкат не случился: GitHub не ответил" in first.stdout
    assert "would send" not in run(server).stdout  # once
    assert data(server, ".deployed_sha").read_text().strip() == server.first


@needs_git
@LINUX_ONLY
def test_a_green_ci_deploys_without_testing_here(server):
    server.env(f"DEPLOY_WINDOW={window(True)}\nGITHUB_CI_TOKEN=x\nGITHUB_REPO=owner/name\n")
    tip = server.push("parse: x\n\nВладельцу: новое")
    proc = run(server, STUB_CI_JSON=GREEN)
    assert proc.returncode == 0, proc.stderr
    assert not any("--target test" in c for c in docker_calls(server))
    assert data(server, ".deployed_sha").read_text().strip() == tip
    assert not data(server, ".deploy_waiting").exists()


@needs_git
@LINUX_ONLY
def test_a_ci_github_never_started_is_no_verdict_and_the_tests_run_here(server):
    server.env(f"DEPLOY_WINDOW={window(True)}\nGITHUB_CI_TOKEN=x\nGITHUB_REPO=owner/name\n")
    tip = server.push("parse: x\n\nВладельцу: новое")
    proc = run(server, STUB_CI_JSON=RED, STUB_JOBS_JSON=UNSTARTED_JOBS)
    assert proc.returncode == 0, proc.stderr
    assert "GitHub did not start CI" in proc.stdout
    assert any("--target test" in c for c in docker_calls(server))
    assert data(server, ".deployed_sha").read_text().strip() == tip
    assert not data(server, ".failed_sha").exists()


# --- what CI checks and the image's «test» stage cannot ---

@needs_git
@LINUX_ONLY
def test_without_ci_a_planner_commit_without_the_owner_line_is_not_deployed(server):
    tip = server.push("parse: x", "planner/parse.py")  # no token: the checks run here
    proc = run(server)
    assert proc.returncode == 0, proc.stderr
    assert "without its «Владельцу:» line" in proc.stdout
    assert docker_calls(server) == []
    assert data(server, ".deployed_sha").read_text().strip() == server.first
    assert data(server, ".failed_sha").read_text().strip() == tip


@needs_git
@LINUX_ONLY
def test_a_refused_commit_does_not_stop_the_ones_on_top_and_now_skips_the_check(server):
    """The line is never added to a commit already on main; after one refusal only the commits on top
    are checked, so the next night deploys the fixed queue, and --now (the owner's word) is not stopped by it."""
    bad = server.push("parse: x", "planner/parse.py")
    run(server)
    assert data(server, ".failed_sha").read_text().strip() == bad
    tip = server.push("parse: y\n\nВладельцу: -", "planner/parse.py")
    proc = run(server)
    assert proc.returncode == 0, proc.stderr
    assert data(server, ".deployed_sha").read_text().strip() == tip
    server.push("parse: z", "planner/parse.py")
    proc = run(server, "--now")
    assert "the «Владельцу:» lines not checked" in proc.stdout


@needs_git
@LINUX_ONLY
def test_a_mini_app_change_waits_while_ci_still_runs(server):
    server.env(f"DEPLOY_WINDOW={window(True)}\nGITHUB_CI_TOKEN=x\nGITHUB_REPO=owner/name\n")
    server.push("webapp: x\n\nВладельцу: новое", "planner/webapp/static/app.js")
    pending = '{"workflow_runs":[{"name":"ci","status":"in_progress"}]}'
    # the runner asleep: its time limit is over
    data(server, ".seen_sha").write_text(f"{git(server.srv, 'ls-remote', 'origin', 'main').split()[0]} 0\n")
    proc = run(server, STUB_CI_JSON=pending)
    assert proc.returncode == 0, proc.stderr
    assert docker_calls(server) == []
    assert "Mini App не проверен в браузере" in data(server, ".deploy_waiting").read_text()
    assert data(server, ".deployed_sha").read_text().strip() == server.first


@needs_git
@LINUX_ONLY
def test_a_mini_app_change_under_a_ci_github_never_started_goes_on_without_e2e(server):
    """«unstarted» is a finished red run nothing re-runs: waiting for it would hold the Mini App every night."""
    server.env(f"DEPLOY_WINDOW={window(True)}\nGITHUB_CI_TOKEN=x\nGITHUB_REPO=owner/name\n")
    tip = server.push("webapp: x\n\nВладельцу: новое", "planner/webapp/static/app.js")
    proc = run(server, STUB_CI_JSON=RED, STUB_JOBS_JSON=UNSTARTED_JOBS)
    assert proc.returncode == 0, proc.stderr
    assert "deployed without its browser tests" in proc.stdout
    assert data(server, ".deployed_sha").read_text().strip() == tip


@needs_git
@LINUX_ONLY
def test_without_a_token_a_mini_app_change_is_tested_here_and_deployed(server):
    tip = server.push("webapp: x\n\nВладельцу: новое", "planner/webapp/static/app.js")
    proc = run(server)
    assert proc.returncode == 0, proc.stderr
    assert "deployed without its browser tests" in proc.stdout
    assert any("--target test" in c for c in docker_calls(server))
    assert data(server, ".deployed_sha").read_text().strip() == tip


@needs_git
@LINUX_ONLY
@pytest.mark.parametrize("jobs", [RAN_JOBS, None], ids=["a job ran and failed", "github did not say"])
def test_a_red_ci_or_one_github_does_not_explain_is_not_deployed(server, jobs):
    server.env(f"DEPLOY_WINDOW={window(True)}\nGITHUB_CI_TOKEN=x\nGITHUB_REPO=owner/name\n")
    tip = server.push("parse: x\n\nВладельцу: новое")
    proc = run(server, STUB_CI_JSON=RED, **({"STUB_JOBS_JSON": jobs} if jobs else {}))
    assert proc.returncode == 0, proc.stderr
    assert "CI failed on GitHub" in proc.stdout
    assert docker_calls(server) == []
    assert data(server, ".deployed_sha").read_text().strip() == server.first
    assert data(server, ".failed_sha").read_text().strip() == tip


@needs_git
@LINUX_ONLY
def test_now_deploys_outside_the_window_and_past_the_retry_pause(server):
    server.env(f"DEPLOY_WINDOW={window(False)}\n")
    tip = server.push("fix: hot\n\nВладельцу: срочная починка")
    data(server, ".failed_sha").write_text(tip + "\n")  # failed a minute ago: cron would wait 30 minutes
    proc = run(server, "--now")
    assert proc.returncode == 0, proc.stderr
    assert data(server, ".deployed_sha").read_text().strip() == tip
    assert "- срочная починка" in data(server, ".changes_pending").read_text()


@needs_git
@LINUX_ONLY
def test_a_failed_build_keeps_the_running_version_and_lists_nothing(server):
    server.push("parse: x\n\nВладельцу: новое")
    proc = run(server, STUB_DOCKER_RC="1")
    assert proc.returncode != 0
    assert "would send (silent): ⚠️ Автодеплой" in proc.stdout  # at night: no sound
    assert data(server, ".deployed_sha").read_text().strip() == server.first
    assert not data(server, ".changes_pending").exists()


@needs_git
@LINUX_ONLY
def test_a_build_that_never_reaches_telegram_is_a_failed_deploy_and_the_previous_image_runs_again(server):
    server.push("parse: x\n\nВладельцу: новое")
    proc = run(server, STUB_NO_HEARTBEAT="1")
    assert proc.returncode != 0
    calls = docker_calls(server)
    up = calls.index("docker compose up -d --no-build")
    assert "docker tag dayilik-planner:2026.11.06-1 dayilik-planner:latest" in calls[up:]  # the running version
    assert calls[-1] == "docker compose up -d --no-build --force-recreate planner"  # rollback.sh's way
    assert "no heartbeat" in proc.stdout  # the reason, in the log
    assert "would send (silent): ⚠️ Автодеплой" in proc.stdout and "вернул 2026.11.06-1" in proc.stdout
    assert data(server, ".deployed_sha").read_text().strip() == server.first  # retried like a failed build
    assert data(server, ".version").read_text().startswith("2026.11.06-1 ")
    assert not data(server, ".changes_pending").exists()
    assert not data(server, ".pinned").exists()  # no pause: the next good commit deploys as usual


@needs_git
@LINUX_ONLY
def test_a_second_deploy_before_the_bot_read_the_first_adds_to_the_file(server):
    server.push("a\n\nВладельцу: первое")
    assert run(server).returncode == 0
    server.push("b\n\nВладельцу: второе")
    assert run(server).returncode == 0
    text = data(server, ".changes_pending").read_text()
    assert text.count("version ") == 2
    assert "- первое" in text and "- второе" in text


# .versions: «version sha7 time subject» per deploy, «failed|rollback sha7 time text»
# per failed one; .version, read by /status, stays «version sha7 subject».
STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+03:00"


def versions(server) -> list[str]:
    path = data(server, ".versions")
    return path.read_text().splitlines() if path.exists() else []


@needs_git
@LINUX_ONLY
def test_a_deploy_line_in_versions_carries_its_time_and_the_running_version_does_not(server):
    tip = server.push("parse: x\n\nВладельцу: новое")
    assert run(server).returncode == 0
    [line] = versions(server)
    assert re.fullmatch(rf"\d{{4}}\.\d\d\.\d\d-\d+ {tip[:7]} {STAMP} parse: x", line), line
    version = line.split()[0]
    assert data(server, ".version").read_text() == f"{version} {tip[:7]} parse: x\n"


@needs_git
@LINUX_ONLY
def test_a_failed_build_is_one_failed_line_however_often_it_is_retried(server):
    tip = server.push("parse: x\n\nВладельцу: новое")
    run(server, STUB_DOCKER_RC="1")
    run(server, "--now", STUB_DOCKER_RC="1")  # the same SHA again: the owner is not told twice, nor is the log
    [line] = versions(server)
    assert re.fullmatch(rf"failed {tip[:7]} {STAMP} не прошёл \(tests\)", line), line


@needs_git
@LINUX_ONLY
def test_a_build_that_never_reaches_telegram_leaves_a_rollback_line(server):
    tip = server.push("parse: x\n\nВладельцу: новое")
    run(server, STUB_NO_HEARTBEAT="1")
    [line] = versions(server)
    assert re.fullmatch(rf"rollback {tip[:7]} {STAMP} откат на 2026\.11\.06-1: .+", line), line


@needs_git
@LINUX_ONLY
def test_a_start_that_fails_brings_the_previous_version_back_and_says_why(server):
    # «compose up» can fail (caddy on busy ports) after it has recreated the bot with the new image: the bookkeeping
    # still runs, and «Работает прежняя версия» is never said of a bot in an unknown state.
    tip = server.push("parse: x\n\nВладельцу: новое")
    proc = run(server, STUB_UP_FAIL="1")
    assert proc.returncode != 0
    calls = docker_calls(server)
    up = calls.index("docker compose up -d --no-build")
    assert "docker tag dayilik-planner:2026.11.06-1 dayilik-planner:latest" in calls[up:]
    assert calls[-1] == "docker compose up -d --no-build --force-recreate planner"
    assert "port is already allocated" in proc.stdout  # the log has compose's own words
    told = [line for line in proc.stdout.splitlines() if line.startswith("would send")]
    assert len(told) == 1 and "вернул 2026.11.06-1" in told[0] and "port is already allocated" in told[0]
    assert data(server, ".version").read_text().startswith("2026.11.06-1 ")
    assert data(server, ".deployed_sha").read_text().strip() == server.first
    assert data(server, ".failed_sha").read_text().strip() == tip  # retried in 30 minutes, like a failed build
    [line] = versions(server)
    assert re.fullmatch(rf"rollback {tip[:7]} {STAMP} откат на 2026\.11\.06-1: .*port is already allocated.*",
                        line), line


@needs_git
@LINUX_ONLY
def test_a_start_that_fails_only_beside_a_healthy_new_bot_keeps_the_new_version_and_says_so_once(server):
    # Caddy alone failing must not roll a healthy bot back every 30 minutes, every night.
    tip = server.push("parse: x\n\nВладельцу: новое")
    proc = run(server, STUB_UP_FAIL="caddy")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not any("--force-recreate" in c for c in docker_calls(server))
    assert data(server, ".deployed_sha").read_text().strip() == tip
    assert not data(server, ".failed_sha").exists()
    told = [line for line in proc.stdout.splitlines() if line.startswith("would send")]
    assert len(told) == 1 and told[0].startswith("would send (silent): ") and "port is already allocated" in told[0]
    [line] = versions(server)
    assert line.startswith(f"{line.split()[0]} {tip[:7]} ")  # an ordinary deploy line
    [incident] = data(server, ".incidents").read_text().splitlines()
    assert re.fullmatch(rf"{STAMP} once compose .*port is already allocated.*", incident), incident
    assert run(server, STUB_UP_FAIL="caddy").stdout.count("would send") == 0  # the same SHA: deployed, not again


@needs_git
@LINUX_ONLY
def test_a_failed_start_that_left_the_old_bot_running_rolls_back_without_waiting(server):
    tip = server.push("parse: x\n\nВладельцу: новое")
    proc = run(server, STUB_UP_FAIL="1", STUB_BOT_IMAGE="sha256:old")
    assert proc.returncode != 0
    assert docker_calls(server)[-1] == "docker compose up -d --no-build --force-recreate planner"
    assert "no heartbeat" not in proc.stdout  # the old bot's heartbeat is not taken for the new one's
    assert data(server, ".deployed_sha").read_text().strip() == server.first
    assert data(server, ".failed_sha").read_text().strip() == tip


@needs_git
@LINUX_ONLY
def test_the_loud_message_when_nothing_can_be_brought_back_comes_once_per_sha(server):
    server.push("parse: x\n\nВладельцу: новое")
    data(server, ".version").unlink()  # no previous version to bring back
    first = run(server, STUB_NO_HEARTBEAT="1")
    assert first.returncode != 0 and first.stdout.count("would send: 🛑") == 1
    again = run(server, "--now", STUB_NO_HEARTBEAT="1")  # past the retry pause, the same SHA
    assert "would send" not in again.stdout
    assert [line.split()[0] for line in versions(server)] == ["failed"]


@needs_git
@LINUX_ONLY
def test_rollback_reads_old_and_timed_lines_and_writes_the_running_version_without_the_time(server):
    data(server, ".versions").write_text(
        "2026.11.06-1 aaaaaaa start\n"
        "failed bbbbbbb 2026-11-07T04:50:00+03:00 не прошёл (tests)\n"
        "2026.11.07-2 bbbbbbb 2026-11-07T05:20:00+03:00 parse: x y\n"
    )
    script = server.srv / "deploy" / "rollback.sh"
    env = {"PATH": f"{server.bin}{os.pathsep}{os.environ['PATH']}", "STUB_LOG": str(server.log), "DEPLOY_DRY": "1"}
    proc = subprocess.run(["bash", str(script), "2026.11.07-2"], env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert data(server, ".version").read_text() == "2026.11.07-2 bbbbbbb parse: x y\n"
    proc = subprocess.run(["bash", str(script), "2026.11.06-1"], env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert data(server, ".version").read_text() == "2026.11.06-1 aaaaaaa start\n"
    listing = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=60).stdout
    assert "* 2026.11.06-1 aaaaaaa start" in listing

def test_an_unknown_argument_is_refused_before_anything_runs():
    proc = subprocess.run(["bash", str(ROOT / "deploy" / "autoupdate.sh"), "--soon"], capture_output=True,
                          text=True, timeout=30)
    assert proc.returncode == 2
    assert "usage" in proc.stdout


# --- the check of the «Владельцу:» lines (deploy/check_trailers.sh) --------------------------------------------


def check(repo: Path, start: str, end: str = "HEAD") -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(repo / "deploy" / "check_trailers.sh"), start, end], capture_output=True,
                          text=True, timeout=30)


@pytest.fixture
def ruled(tmp_path):
    """A repo whose history starts before the rule: an old planner/ commit without a line, then the script."""
    repo = tmp_path / "r"
    (repo / "planner").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "old: before the rule", "planner/a.py")
    (repo / "deploy").mkdir()
    shutil.copy(ROOT / "deploy" / "check_trailers.sh", repo / "deploy" / "check_trailers.sh")
    return repo, commit(repo, "ci: the rule\n\nВладельцу: -")


@needs_git
def test_a_planner_commit_without_the_owner_line_turns_ci_red_and_is_named(ruled):
    repo, rule = ruled
    commit(repo, "parse: x\n\nВладельцу: новое", "planner/b.py")
    commit(repo, "board: forgot the line", "planner/c.py")
    proc = check(repo, rule)
    assert proc.returncode == 1
    assert "board: forgot the line" in proc.stdout and "parse: x" not in proc.stdout


@needs_git
def test_tests_docs_a_dash_and_the_commits_before_the_rule_pass(ruled):
    repo, rule = ruled
    commit(repo, "tests: more", "tests_x.py")
    commit(repo, "refactor: one scorer\n\nВладельцу: -", "planner/d.py")
    root = git(repo, "rev-list", "--max-parents=0", "HEAD")
    assert check(repo, rule).returncode == 0
    assert check(repo, root).returncode == 0  # the old planner/ commit predates the script: not checked
    assert check(repo, "0" * 40).returncode == 0  # a new branch: the tip alone
