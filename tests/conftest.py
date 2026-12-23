import os
import shlex
import socket
import sys
from datetime import datetime
from importlib.util import find_spec
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from planner.clock import FixedClock
from planner.config import Settings
from planner.db import Database

if find_spec("planner.packs.owner") is None:  # a copy without that file: sample values
    from tests.support import owner_pack

    sys.modules["planner.packs.owner"] = owner_pack

MSK = ZoneInfo("Europe/Moscow")
LOCAL_HOSTS = ("127.0.0.1", "::1", "localhost")
REPO = Path(__file__).resolve().parent.parent


def _tree(*roots: Path) -> dict[str, tuple[int, int]]:
    """Every file and folder under the roots as {path: (mtime_ns, size)}; a root that does not exist is empty."""
    seen: dict[str, tuple[int, int]] = {}
    for root in roots:
        for folder, folders, names in os.walk(root):
            for name in (*folders, *names):
                path = os.path.join(folder, name)
                try:
                    stat = os.stat(path)
                except OSError:  # gone between the walk and the stat
                    continue
                seen[path] = (stat.st_mtime_ns, stat.st_size)
    return seen


@pytest.fixture(autouse=True, scope="session")
def _tests_write_nothing_into_the_repo():
    """No test writes into the repo's data/ (the owner's files: about.md, parse_misses.jsonl, ...) or tests/data/
    (the fixtures): the run fails, naming what appeared or changed (find the writer by grepping the names in
    tests/). The cwd of every test is its tmp_path (_isolated_settings), so what this still catches is a write
    by an absolute path. Two walks per session, not one per test."""
    roots = {REPO / "data", REPO / "tests" / "data", Path.cwd() / "data"}  # the last: «data» as the code sees it
    before = _tree(*roots)
    yield
    after = _tree(*roots)
    touched = sorted(path for path in after if after[path] != before.get(path))
    if touched:
        shown = "\n  ".join(os.path.relpath(path, REPO) for path in touched[:20])
        pytest.fail(f"the tests wrote into the repo's data/ or tests/data/ ({len(touched)} paths): build Settings with "
                    f"data_dir=str(tmp_path) and write only under tmp_path\n  {shown}", pytrace=False)


def pytest_configure(config):
    config.addinivalue_line("markers", "nonprod(**settings): a branch the owner's prod does not run (tests/fakes.py)")


@pytest.fixture(autouse=True)
def _nonprod(request):
    """@pytest.mark.nonprod(...): make_env and live_env build the env with those settings instead of prod's."""
    from tests.fakes import NONPROD

    marker = request.node.get_closest_marker("nonprod")
    NONPROD.clear()
    if marker is not None:
        NONPROD.update(marker.kwargs)
    yield
    NONPROD.clear()


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch, tmp_path):
    """Tests never see the developer's or the server's environment: an exported ITMO_USERNAME or ICLOUD_* would
    switch real integrations on inside a test. And every test starts in its own empty folder: the default
    data_dir is the relative «data», so a test that builds Settings without data_dir writes into its tmp_path,
    not into ./data of the repo (tests read repo files through __file__, never through the cwd)."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def _no_shipped_announcements(monkeypatch, tmp_path):
    """The guests' news in planner/announcements stays out of other tests' chats (services/announce): a test that
    runs the deploy job sees an empty folder; tests/test_announce.py reads the shipped files by their path."""
    from planner.services import announce

    empty = tmp_path / "announcements"
    empty.mkdir(exist_ok=True)
    monkeypatch.setattr(announce, "FOLDER", empty)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No test may open a connection to the outside world (fakes and MockTransport only); local sockets such as
    asyncio's self-pipe keep working."""
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def guard(sock, address):
        if sock.family == socket.AF_UNIX or (isinstance(address, tuple) and address[0] in LOCAL_HOSTS):
            return True
        raise RuntimeError(f"network access in a test: {address!r}")

    def connect(self, address):
        guard(self, address)
        return real_connect(self, address)

    def connect_ex(self, address):
        guard(self, address)
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)


@pytest.fixture(autouse=True)
def virtual_time(monkeypatch):
    """Telegram's pace (planner/tg.py) on virtual time, its own for every test: a 429 or a burst never sleeps for real,
    and one test's sends never slow the next one's."""
    from planner import tg
    from tests.fakes import VirtualTime

    time = VirtualTime()
    if hasattr(tg, "Pace"):
        monkeypatch.setattr(tg, "PACE", tg.Pace(clock=time.monotonic, sleep=time.sleep))
    return time


@pytest.fixture
def clock():
    # Friday 16 Oct 2026, 12:00 MSK
    return FixedClock(datetime(2026, 10, 16, 12, 0, tzinfo=MSK))


@pytest.fixture
async def db():
    database = Database(":memory:")
    await database.connect()
    yield database
    await database.close()


@pytest.fixture
async def both(db, clock):
    """make_env as the owner lives (a name kept from the days of the cards mode, see tests/test_flow.py)."""
    from planner.models import ItemStatus
    from tests.fakes import make_env

    e = await make_env(db, clock)
    e.cards_mode = False
    e.new_status = ItemStatus.ACTIVE  # a new line's item
    return e


@pytest.fixture
async def bot():
    from tests.fakes import test_bot

    b = test_bot()
    yield b
    await b.session.close()


def pytest_terminal_summary(terminalreporter, config):
    """The order is random (pytest-randomly, CI); -q hides the header that names the seed, so the line above the
    result does: a red run comes back in the same order with it. Nothing under -p no:randomly (the server's stage)."""
    seed = getattr(config.option, "randomly_seed", None)
    if not isinstance(seed, int) or not getattr(config.option, "randomly_reorganize", False):
        return
    args, given = [], iter(config.invocation_params.args)  # the run's own selection, without its old seed
    for arg in given:
        if arg == "--randomly-seed":
            next(given, None)
        elif not arg.startswith("--randomly-seed="):
            args.append(arg)
    again = shlex.join(["uv", "run", "pytest", *args, "-p", "randomly", f"--randomly-seed={seed}"])
    terminalreporter.write_line(f"random order; the same one: {again}")
