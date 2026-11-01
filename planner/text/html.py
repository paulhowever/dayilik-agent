"""The model's text as Telegram HTML (the assistant and the history answers)."""

from __future__ import annotations

import re
from html import escape

from planner.text.answer import tidy

_ALLOWED_TAGS = ("b", "i", "u", "s", "code", "blockquote")
_TAGS = "|".join(_ALLOWED_TAGS)
_ESCAPED_TAG_RE = re.compile(rf"&lt;(/?)({_TAGS})&gt;")
_TAG_RE = re.compile(rf"<(/?)({_TAGS})>")
_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_MD_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_HEADING_RE = re.compile(r"(?m)^#{1,6}\s*(.+?)\s*#*$")
_MD_BULLET_RE = re.compile(r"(?m)^(\s*)[-*]\s+")


def to_html(text: str) -> str:
    """The model's answer as safe Telegram HTML: only simple tags survive, markdown becomes tags,
    everything else is escaped; unbalanced tags fall back to plain text. A list in one line through «;» becomes
    lines (tidy)."""
    text = tidy(text)
    text = _MD_HEADING_RE.sub(r"<b>\1</b>", text)
    text = _MD_BOLD_RE.sub(lambda m: f"<b>{m.group(1) or m.group(2)}</b>", text)
    text = _MD_CODE_RE.sub(r"<code>\1</code>", text)
    text = _MD_BULLET_RE.sub(r"\1• ", text)
    html = _ESCAPED_TAG_RE.sub(lambda m: f"<{m.group(1)}{m.group(2)}>", escape(text, quote=False))
    stack: list[str] = []
    for closing, tag in _TAG_RE.findall(html):
        if not closing:
            stack.append(tag)
        elif not stack or stack.pop() != tag:
            stack.append("broken")
            break
    if stack:
        return escape(_TAG_RE.sub("", text), quote=False)
    return html
