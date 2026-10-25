
from __future__ import annotations

import re

CARD = "[карта]"
ACCOUNT = "[счёт]"
CODE = "[код]"

_CARD_RE = re.compile(r"(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){10,30}\b")
_ACCOUNT_RE = re.compile(r"(?<!\d)(?:\d[ ]?){19}\d(?!\d)")  # 20-digit Russian account numbers
_CODE_CONTEXT_RE = re.compile(
    r"…"
    r"(?P<gap>[^\d\n]{0,30})(?P<code>(?:[A-Z]-)?\d(?:[ \-]?\d){3,7})(?!\d)",
    re.IGNORECASE,
)
_CODE_BEFORE_RE = re.compile(
    r"…", re.IGNORECASE
)


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


_GROUPED_CARD_RE = re.compile(r"^\d{4}([ \-])\d{4}\1\d{4}\1\d{4}(?:\1\d{1,3})?$")


def _card_sub(m: re.Match[str]) -> str:
    raw = m.group(0)
    digits = re.sub(r"\D", "", raw)
    if 13 <= len(digits) <= 19 and (_luhn_ok(digits) or _GROUPED_CARD_RE.match(raw.strip())):
        return CARD
    return raw


def redact(text: str) -> str:
    if not text:
        return text
    text = _IBAN_RE.sub(ACCOUNT, text)
    text = _ACCOUNT_RE.sub(ACCOUNT, text)
    text = _CARD_RE.sub(_card_sub, text)
    text = _CODE_CONTEXT_RE.sub(lambda m: f"{m['kw']}{m['gap']}{CODE}", text)
    text = _CODE_BEFORE_RE.sub(lambda m: f"{CODE}{m['gap']}{m['kw']}", text)
    return text
