
from __future__ import annotations

from copy import deepcopy
from typing import Any

_EMPTY_HINT = {
    "string": "Пустая строка, если значения нет.",
    "integer": "0, если значения нет.",
    "number": "0, если значения нет.",
    "object": "Объект с пустыми строками, если значения нет.",
}

Path_ = tuple[str, ...]


def closed(node: Any) -> Any:
    """The schema with every object closed (additionalProperties: false): the APIs answer 400 to an open one.

    Nothing else changes (the SDK's transform_schema chokes on type lists like ["string", "null"])."""
    if isinstance(node, list):
        return [closed(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {k: closed(v) for k, v in node.items()}
    if (out.get("type") == "object" or "properties" in out) and "additionalProperties" not in out:
        out["additionalProperties"] = False
    return out


def _allow_empty(node: dict[str, Any]) -> None:
    if node.get("type") == "string" and "enum" in node and "" not in node["enum"]:
        node["enum"] = [*node["enum"], ""]
    for sub in (node.get("properties") or {}).values():
        if isinstance(sub, dict):
            _allow_empty(sub)


def adapt_schema(schema: dict[str, Any]) -> tuple[dict[str, Any], list[Path_]]:
    nullable: list[Path_] = []

    def conv(node: Any, path: Path_) -> Any:
        if not isinstance(node, dict):
            return node
        if "anyOf" in node:
            options = [o for o in node["anyOf"] if isinstance(o, dict)]
            non_null = [o for o in options if o.get("type") != "null"]
            base = conv(deepcopy(non_null[0] if non_null else options[0]), path)
            if len(non_null) < len(options):
                kind = base.get("type", "string")
                parts = (node.get("description"), base.get("description"), _EMPTY_HINT.get(kind))
                desc = " ".join(x for x in parts if x)
                base["description"] = desc
                _allow_empty(base)
                nullable.append(path)
            return base
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key == "properties" and isinstance(value, dict):
                out[key] = {name: conv(sub, (*path, name)) for name, sub in value.items()}
            elif key == "items":
                out[key] = conv(value, (*path, "*"))
            else:
                out[key] = deepcopy(value)
        return out

    return conv(deepcopy(schema), ()), nullable


def _is_empty(value: Any) -> bool:
    if value is None or value == "" or (isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0):
        return True
    if isinstance(value, dict):
        return all(_is_empty(v) for v in value.values())
    return False


def restore_nulls(data: Any, paths: list[Path_]) -> Any:
    def walk(node: Any, path: Path_) -> None:
        if not path or node is None:
            return
        head, rest = path[0], path[1:]
        if head == "*":
            if isinstance(node, list):
                for item in node:
                    walk(item, rest)
            return
        if not isinstance(node, dict) or head not in node:
            return
        if rest:
            walk(node[head], rest)
        elif _is_empty(node[head]):
            node[head] = None

    for p in sorted(paths, key=len, reverse=True):  # inner fields first, then their parents
        walk(data, p)
    return data
