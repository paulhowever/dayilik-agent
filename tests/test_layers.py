"""Architecture rules kept by tests, not by discipline.

- The core (planner/ outside features/) does not import the features: only the plugin contract
  (planner.features.base) and the lazy loader in context.py (planner.features.load_features).
- A feature imports another feature only along an edge listed in FEATURE_EDGES: a new edge is a change to this list,
  seen in review.
- planner/text imports only models, the clock and itself.
- Two contexts built in one process (two databases) share no state.
"""

from __future__ import annotations

import ast
from importlib import import_module
from pathlib import Path

from planner.db import Database
from planner.features import load_features
from planner.models import Item, ItemStatus, ItemType
from tests.fakes import make_env

ROOT = Path(__file__).resolve().parent.parent
PLANNER = ROOT / "planner"

# The plugin contract every layer may name.
CONTRACT = "planner.features.base"
# The one core module that loads the features (lazily, inside build_context).
LOADER = {"planner.context": {"planner.features", "planner.features.load_features"}}
# (importer, imported) feature packages.
FEATURE_EDGES = {
    ("myitmo", "group"),  # the groupmates' chat gets the online-class links
    ("group", "signup"),  # /slots in the groupmates' chat
    ("group", "praise"),  # the cheer on «сдал …» in the groupmates' chat
    ("links", "schedule"),  # ITMO-day list and reminder rule
    ("group", "study"),  # the groupmates' chat shows the study feature's lists; study itself needs no chat
    ("markets", "proactive"),  # the AI radar's post: per-article «Прочитал / Мимо» buttons
}


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imports(path: Path) -> set[str]:
    """Every module this file imports (absolute names), lazy imports and TYPE_CHECKING ones included."""
    module = _module_name(path)
    package = module.split(".") if path.name == "__init__.py" else module.split(".")[:-1]
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - (node.level - 1)]
                name = ".".join(base + ([node.module] if node.module else []))
            else:
                name = node.module or ""
            found.add(name)
            found.update(f"{name}.{alias.name}" for alias in node.names)  # `from planner import features`
    return found


def _modules() -> dict[str, set[str]]:
    return {_module_name(p): _imports(p) for p in sorted(PLANNER.rglob("*.py"))}


def _is_feature(name: str) -> bool:
    return name == "planner.features" or name.startswith("planner.features.")


def test_the_core_does_not_import_the_features():
    bad = []
    for module, imports in _modules().items():
        if _is_feature(module):
            continue
        for name in imports:
            if not _is_feature(name) or name == CONTRACT or name.startswith(CONTRACT + "."):
                continue
            if name in LOADER.get(module, ()):
                continue
            bad.append(f"{module} -> {name}")
    assert not bad, "the core imports a feature:\n" + "\n".join(sorted(bad))


def test_text_is_the_bottom_layer():
    """planner/text formats and parses: it takes values (a Clock, an Item), never the context or a service."""
    allowed = ("planner.text", "planner.models", "planner.clock")
    bad = [f"{module} -> {name}" for module, imports in _modules().items() if module.startswith("planner.text")
           for name in imports if name.startswith("planner") and not name.startswith(allowed)]
    assert not bad, bad


def _feature_edges() -> dict[tuple[str, str], list[str]]:
    edges: dict[tuple[str, str], list[str]] = {}
    for module, imports in _modules().items():
        parts = module.split(".")
        if len(parts) < 3 or parts[1] != "features":
            continue
        for name in imports:
            other = name.split(".")
            if len(other) < 3 or other[:2] != ["planner", "features"] or other[2] in (parts[2], "base"):
                continue
            edges.setdefault((parts[2], other[2]), []).append(f"{module} -> {name}")
    return edges


def test_features_import_each_other_only_along_listed_edges():
    edges = _feature_edges()
    unlisted = {edge: where for edge, where in edges.items() if edge not in FEATURE_EDGES}
    assert not unlisted, f"a new edge between features (add it to FEATURE_EDGES in review): {unlisted}"


def test_every_listed_edge_still_exists():
    here = {(a, b) for a, b in FEATURE_EDGES if (PLANNER / "features" / a).is_dir()}  # a copy may lack a feature
    stale = here - set(_feature_edges())
    assert not stale, f"FEATURE_EDGES lists edges the code no longer has: {stale}"


async def test_two_contexts_in_one_process_share_no_state(db, clock):
    other_db = Database(":memory:")
    await other_db.connect()
    try:
        creds = {"itmo_username": "1", "itmo_password": "p", "course_site_email": "e", "course_site_password": "p"}
        a = await make_env(db, clock, features=load_features(), **creds)
        b = await make_env(other_db, clock, features=load_features(), **creds)
        assert a.ctx.extras is not b.ctx.extras
        assert a.ctx.features and len(a.ctx.features) == len(b.ctx.features)
        await a.ctx.kv.set("bot_topic", "asks")
        assert await b.ctx.kv.get("bot_topic") == "bot"
        await a.ctx.items.insert(Item(type=ItemType.TASK, title="только у A", topic="summary",
                                      status=ItemStatus.ACTIVE))
        assert "только у A" in [i.title for i in await a.ctx.items.open_items()]
        assert "только у A" not in [i.title for i in await b.ctx.items.open_items()]
        # The feature objects are one per process; what they keep per context is not shared.
        features = {f.name: f for f in load_features()}
        for name, state in (("myitmo", lambda f, c: f.client(c)), ("homework", lambda f, c: f.vk_client(c)),
                            ("board", lambda f, c: f.board(c)), ("sport", lambda f, c: f.service(c)),
                            ("markets", lambda f, c: f.service(c)), ("signup", lambda f, c: f.http(c)),
                            ("media", lambda f, c: f.albums(c)),
                            ("rhythm", lambda f, c: import_module("planner.features.rhythm.store").store(c))):
            if name not in features:  # not in this copy
                continue
            first, second = state(features[name], a.ctx), state(features[name], b.ctx)
            assert first is not None and first is not second, name
            assert state(features[name], a.ctx) is first, name  # cached for the context
        for env in (a, b):
            for feature in env.ctx.features:
                await feature.on_shutdown(env.ctx)
    finally:
        await other_db.close()


# A key of the settings registry is written by save_setting only: it journals the change for /undo, re-arms the jobs
# and runs the key's hooks. A bare kv.set skips all three, so /undo then takes back
# the action BEFORE (/hide, for one). The exceptions are writes that are not the person's own settings
# action; a new one is a change to this list, seen in review: (file, key) -> why.
KV_SET_EXCEPTIONS = {
    ("planner/features/study/__init__.py", "study_group"):
        "the owner's tap in the guest's base: the guest's /undo must not take back the owner's decision",
    ("planner/services/access/setup.py", "call_name"):
        "the setup's default (his Telegram name) filled at «Согласен», not a change he made",
    ("planner/services/chat_actions/memory.py", "memory_refused"): "the /memory store's own list, see _note_refused",
    ("planner/services/chat_actions/memory.py", "memory_facts"): "the /memory store: its own list and «Не то»",
    ("planner/services/intake.py", "glossary_msg_id"): "the bot's bookkeeping of the pinned glossary message",
    ("planner/bot/handlers_core.py", "glossary_msg_id"): "the bot's bookkeeping of the pinned glossary message",
    ("planner/services/setting_save.py", "<key>"): "save_setting itself",
    ("planner/services/actions.py", "<entry.before['key']>"): "/undo putting the old value back",
}


def _string_constants() -> dict[str, set[str]]:
    """NAME -> values of every module-level `NAME = "text"` in planner/, to read `kv.set(WIZARD, ...)`."""
    found: dict[str, set[str]] = {}
    for path in PLANNER.rglob("*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        found.setdefault(target.id, set()).add(node.value.value)
    return found


def test_a_registered_setting_is_not_written_through_kv_set():
    from planner.settings import REGISTRY, register

    for feature in load_features():
        register(*feature.settings())
    constants = _string_constants()
    used: set[tuple[str, str]] = set()
    bare: dict[tuple[str, str], list[int]] = {}
    for path in sorted(PLANNER.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "set"
                    and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "kv" and node.args):
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                keys = {arg.value}
            else:  # a constant (JOINED, wizard.WIZARD) is read by its name; an f-string or variable is not checkable
                name = arg.id if isinstance(arg, ast.Name) else arg.attr if isinstance(arg, ast.Attribute) else ""
                keys = constants.get(name, set()) or {f"<{ast.unparse(arg)}>"}
            for key in keys:
                if key in REGISTRY or (rel, key) in KV_SET_EXCEPTIONS:
                    used.add((rel, key))
                    bare.setdefault((rel, key), []).append(node.lineno)
    new = {k: lines for k, lines in bare.items() if k not in KV_SET_EXCEPTIONS and k[1] in REGISTRY}
    assert not new, f"a setting written by kv.set, not save_setting (so /undo skips it): {new}"
    stale = set(KV_SET_EXCEPTIONS) - used
    assert not stale, f"KV_SET_EXCEPTIONS lists writes the code no longer has: {stale}"
