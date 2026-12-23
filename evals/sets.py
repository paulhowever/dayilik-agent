
from __future__ import annotations

from evals import tasks, tasks_two
from evals.tasks import Task

FIRST, SECOND = "first", "second"
SETS: dict[str, tuple[Task, ...]] = {FIRST: tasks.TASKS, SECOND: tasks_two.TASKS}
SHA256 = "6148f319ce4f3b0c6b77dd3ab553d65ab42423a477d577b75a58df3e46a43c7d"  # of tasks_two.py
