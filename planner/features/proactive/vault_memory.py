"""The «запомни» facts and the class links as markdown in data/vault_out/memory, so the
vault's graph draws facts, subjects and months as nodes. One file per theme (a subject the code found in the text,
else «прочее»), each line links its month ([[2026-11]], by `at`) and its subject; index.md links the themes and
months. The code picks the links, never a model; people are not nodes. Written by vault_out.export
only when the text changed."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from planner.services.chat_actions.memory import is_inferred
from planner.text.ru import clip
from planner.text.study import link_label

if TYPE_CHECKING:
    from planner.context import AppContext

OTHER = "прочее"
LINE_CHARS = 300
_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})")
_BAD_NAME = re.compile(r'[\\/:*?"<>|#^\[\]]')


def _theme(text: str, subjects: dict[str, str]) -> str:
    """The subject named in the text (its full name or its short, a case ending forgiven), the longest name first."""
    low = text.lower()
    for name, full in sorted(subjects.items(), key=lambda p: -len(p[0])):
        stem = name[:-1] if len(name) >= 5 else name  # «стата» is «стате» in «по стате»: a case ending is cut
        if re.search(rf"(?<!\w){re.escape(stem)}{'' if stem != name else r'(?!\w)'}", low):
            return full
    return OTHER


async def memory_files(ctx: AppContext) -> dict[str, str]:
    """{path under memory/: markdown body}; empty when there is nothing to remember."""
    shorts = await ctx.glossary.all()
    subjects = {s.lower(): f for s, f in shorts.items()} | {f.lower(): f for f in shorts.values()}
    subjects = {k: _BAD_NAME.sub(" ", v).strip() for k, v in subjects.items() if k and v}
    themes: dict[str, list[str]] = {}
    months: set[str] = set()

    def put(theme: str, text: str, month: str | None) -> None:
        links = (f" [[{month}]]" if month else "") + (f" [[{theme}]]" if theme != OTHER else "")
        themes.setdefault(theme, []).append(f"- {clip(text, LINE_CHARS, squash=True)}{links}")
        if month:
            months.add(month)

    for f in await ctx.kv.get("memory_facts") or []:
        if isinstance(f, dict) and f.get("text"):
            m = _MONTH_RE.match(str(f.get("at") or ""))
            mark = " (вывел сам)" if is_inferred(f) else ""  # a guess of the bot's, not his word
            put(_theme(str(f["text"]), subjects), str(f["text"]) + mark, f"{m[1]}-{m[2]}" if m else None)
    for k, v in dict(await ctx.kv.get("class_links") or {}).items():
        put(_theme(str(k), subjects), f"ссылка на «{k}» — его {link_label(str(v))}", None)
    if not themes:
        return {}
    files = {f"{t}.md": f"# {t}\n\n" + "\n".join(rows) + "\n" for t, rows in themes.items()}
    index = ["# Память бота", "", "## Темы", *(f"- [[{t}]]" for t in sorted(themes)),
             "", "## Месяцы", *(f"- [[{m}]]" for m in sorted(months))]
    files["index.md"] = "\n".join(index) + "\n"
    return files
