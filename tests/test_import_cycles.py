"""Each services module imports alone (no cycle that only works in one import order), and dispatch imports
plan_input at the top: the replies the chat path needs live in services/replies, so nothing is imported lazily."""

from __future__ import annotations

import ast
import pkgutil
import subprocess
import sys
from pathlib import Path

import planner.services

ROOT = Path(__file__).resolve().parent.parent
SERVICES = sorted(f"planner.services.{m.name}" for m in pkgutil.iter_modules(planner.services.__path__))


def test_services_found() -> None:
    assert "planner.services.dispatch" in SERVICES and "planner.services.replies" in SERVICES


def test_each_imports_alone_in_a_fresh_interpreter() -> None:
    procs = {m: subprocess.Popen([sys.executable, "-c", f"import {m}"], cwd=ROOT, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.PIPE, text=True) for m in SERVICES}
    failed = {}
    for module, proc in procs.items():
        _, err = proc.communicate(timeout=120)
        if proc.returncode != 0:
            failed[module] = err.strip().splitlines()[-1:]
    assert failed == {}


def test_dispatch_has_no_lazy_import() -> None:
    tree = ast.parse((ROOT / "planner/services/dispatch.py").read_text(encoding="utf-8"))
    lazy = [node.lineno for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef)
            for node in ast.walk(fn) if isinstance(node, ast.Import | ast.ImportFrom)]
    assert lazy == []
