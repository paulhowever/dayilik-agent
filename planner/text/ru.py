"""Small Russian-text helpers shared by features: plural forms, clipping, decimal comma."""

from __future__ import annotations


def plural(n: int, one: str, few: str, many: str) -> str:
    """1 день, 2 дня, 5 дней (11-14 are «many»; the sign is ignored)."""
    n = abs(n) % 100
    if 11 <= n <= 19:
        return many
    if n % 10 == 1:
        return one
    if 2 <= n % 10 <= 4:
        return few
    return many


def with_count(n: int, one: str, few: str, many: str) -> str:
    return f"{n} {plural(n, one, few, many)}"


def clip(text: str, limit: int, *, squash: bool = False) -> str:
    """Cut to `limit` characters with «…»; squash=True first collapses whitespace (one-line text)."""
    if squash:
        text = " ".join(text.split())
        return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
    return text if len(text) <= limit else text[: limit - 1] + "…"


def fmt_decimal(text: str) -> str:
    """Russian decimal comma: '1.5' -> '1,5'."""
    return text.replace(".", ",")
