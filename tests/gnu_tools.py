"""GNU stat, timeout and flock, which the deploy scripts use on the server: their tests run where these are (Linux, a
Mac with coreutils' gnubin and flock on PATH) and skip elsewhere. A CI runner must have them: a skip there is a
green run that never checked the deploy, so test_deploy_scripts fails on a runner without them."""

import shutil
import subprocess

import pytest


def available() -> bool:
    if not (shutil.which("flock") and shutil.which("timeout")):
        return False
    return subprocess.run(["stat", "-c", "%Y", "/"], capture_output=True).returncode == 0


GNU_ONLY = pytest.mark.skipif(not available(), reason="GNU stat/timeout/flock (Linux, or gnubin on a Mac)")
