"""The claim registry gate, in the spirit of test_layers.py: every string in planner/
that reads as a claim of a change or of «nothing to change» — «✅ перенёс: {}», «Уже так: {} · {}», «🗑 убрал из
плана» — is listed in tests/integration/claims.py REGISTRY with its class (CHANGE / NOOP / PROPOSAL / REFUSAL), or in
IGNORED (a prompt to the model, a pattern). A new claim text cannot land unclassified, so it lands with a scenario
under the contract in mind: a claim text no test knows about is where a false «done» slips in."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

from tests.integration import claims

ROOT = Path(__file__).resolve().parent.parent
_PATTERN_CALLS = {"compile", "search", "match", "fullmatch", "sub", "subn", "findall", "finditer", "split"}
_LOG_CALLS = {"debug", "info", "warning", "error", "exception", "critical"}


def _template(node: ast.AST) -> str | None:
    """A literal as the bot would show it, «{}» for each field of an f-string."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
    return None


def _skipped(tree: ast.AST) -> set[int]:
    """Docstrings, the parts of an f-string, regex patterns and log lines: never shown as a claim."""
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                skip.add(id(first.value))
        elif isinstance(node, ast.JoinedStr):
            skip |= {id(n) for n in ast.walk(node) if n is not node}
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            name = owner.id if isinstance(owner, ast.Name) else ""
            if (name == "re" and node.func.attr in _PATTERN_CALLS) or (
                    name in ("log", "logger", "logging") and node.func.attr in _LOG_CALLS):
                skip |= {id(n) for arg in node.args for n in ast.walk(arg)}
    return skip


def scan(planner: Path) -> Iterator[tuple[str, str, str]]:
    """(file:line, template, the lexicon's class) for every literal that reads as a change or a no-op claim."""
    for path in sorted(planner.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip = _skipped(tree)
        for node in ast.walk(tree):
            template = None if id(node) in skip else _template(node)
            if template and (guess := claims.flagged(template)):
                yield f"{path.relative_to(planner.parent).as_posix()}:{node.lineno}", template, guess


FOUND = list(scan(ROOT / "planner"))


def test_every_claim_text_in_planner_is_classified():
    new = [f"{where}: new claim text {claims.key(t)!r} (reads as {guess}) — classify it in "
           "tests/integration/claims.py REGISTRY (CHANGE / NOOP / PROPOSAL / REFUSAL) or IGNORED"
           for where, t, guess in FOUND if claims.key(t) not in claims.REGISTRY and claims.key(t) not in claims.IGNORED]
    assert not new, "\n".join(new)


def test_every_class_is_one_of_four():
    assert set(claims.REGISTRY.values()) <= {claims.CHANGE, claims.NOOP, claims.PROPOSAL, claims.REFUSAL}


def test_the_gate_sees_a_new_claim(tmp_path):
    """The positive control: a claim text added to a module is found with its line."""
    module = tmp_path / "planner" / "x.py"
    module.parent.mkdir()
    module.write_text('"""Doc: перенёс."""\nimport re\nOK = re.compile("убрал")\n\n'
                      'def f(day):\n    return f"✅ <i>перенёс на {day}</i>"\n', encoding="utf-8")
    assert [(w, t) for w, t, _ in scan(module.parent)] == [("planner/x.py:6", "✅ <i>перенёс на {}</i>")]
