"""pyright (basic, [tool.pyright] in pyproject.toml) against a baseline: old findings are tolerated, new fail.

    uv run python -m scripts.typecheck            # exit 1 when a file has more findings of a rule than before
    uv run python -m scripts.typecheck --update   # after fixing some: write the smaller baseline

pyright has no baseline of its own; this counts findings per (file, rule), so moving code within a file is not
a new finding, and a fixed one lowers the count for good once the baseline is updated.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "pyright_baseline.json"


def findings() -> Counter[str]:
    out = subprocess.run(["pyright", "--outputjson"], cwd=ROOT, capture_output=True, text=True, check=False).stdout
    data = json.loads(out)
    counts: Counter[str] = Counter()
    for d in data.get("generalDiagnostics", []):
        if d.get("severity") != "error":
            continue
        rel = Path(d["file"]).resolve().relative_to(ROOT).as_posix()
        counts[f"{rel}::{d.get('rule', 'error')}"] += 1
    return counts


def main(argv: list[str]) -> int:
    now = findings()
    if "--update" in argv:
        BASELINE.write_text(json.dumps(dict(sorted(now.items())), indent=1, ensure_ascii=False) + "\n",
                            encoding="utf-8")
        print(f"baseline: {sum(now.values())} findings in {len(now)} file/rule pairs")
        return 0
    base = Counter(json.loads(BASELINE.read_text(encoding="utf-8"))) if BASELINE.exists() else Counter()
    new = {k: now[k] - base[k] for k in now if now[k] > base[k]}
    for key, extra in sorted(new.items()):
        print(f"new: {key} +{extra}")
    fixed = sum((base - now).values())
    if fixed:
        print(f"{fixed} findings fewer than the baseline: run with --update")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
