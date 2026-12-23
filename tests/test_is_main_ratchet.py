"""A guard on `is_main`.

`is_main` was split into `runs_instance` (the process's host), `forum` (a planner group with topics) and rights, and
removed. It must not come back under planner/: a context says which of them it means.
"""

from __future__ import annotations

import re
from pathlib import Path

PLANNER = Path(__file__).resolve().parent.parent / "planner"
NAME = re.compile(r"\bis_main\b")


def test_planner_never_names_is_main():
    found = {
        path.relative_to(PLANNER).as_posix(): n
        for path in sorted(PLANNER.rglob("*.py"))
        if (n := len(NAME.findall(path.read_text(encoding="utf-8"))))
    }
    assert not found, f"is_main is gone — use ctx.runs_instance / ctx.forum / services.rights (file: count): {found}"
