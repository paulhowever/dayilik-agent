"""Remove card numbers, account numbers and confirmation codes before any text reaches an LLM.

False positives only cost a little parsing quality; misses leak secrets, so codes are matched on both
sides of the keyword ("код: 482913", "482913 is your code").
"""

from __future__ import annotations

import re

CARD = "[карта]"
ACCOUNT = "[счёт]"
CODE = "[код]"

_CARD_RE = re.compile(r"(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){10,30}\b")
_ACCOUNT_RE = re.compile(r"(?<!\d)(?:\d[ ]?){19}\d(?!\d)")  # 20-digit Russian account numbers
_KEYWORDS = (
    r"код|кода|коду|кодом|коды|code|codes|passcode|пароль|пароля|password|otp|pin|пин|пин-код|cvc|cvv|"
    r"одноразов\w*"
)
# keyword, then up to three short words ("код для входа:", "your code is"), then a 3–8 digit code
_CODE_AFTER_RE = re.compile(
    rf"(?<![\w-])(?P<kw>{_KEYWORDS})(?![\w-])(?P<gap>[^\w\n]{{0,3}}(?:[a-zа-яё]{{1,15}}[^\w\n]{{1,3}}){{0,3}})"
    r"(?P<code>(?:[A-Z]-)?\d{3,8})(?![\d.:])",
    re.IGNORECASE,
)
# "482913 is your Telegram login code", "G-482910 — ваш код"
_CODE_BEFORE_RE = re.compile(
    r"(?<![\w.:-])(?P<code>(?:[A-Z]-)?\d{4,8})(?![\d.:])(?P<gap>[^\n\d]{0,40}?)(?P<kw>\b(?:code|код|кода)\b)",
    re.IGNORECASE,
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
    text = _CODE_AFTER_RE.sub(lambda m: f"{m['kw']}{m['gap']}{CODE}", text)
    text = _CODE_BEFORE_RE.sub(lambda m: f"{CODE}{m['gap']}{m['kw']}", text)
    return text
