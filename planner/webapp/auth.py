"""Telegram's initData check (core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app).

secret = HMAC_SHA256(key="WebAppData", msg=bot_token); hash = hex(HMAC_SHA256(key=secret, msg=data_check_string)),
where data_check_string is every `k=v` but hash, sorted by key, joined by "\\n". Older than max_age or more than
FUTURE seconds ahead: refused, the page asks to reopen it from the bot's menu."""

from __future__ import annotations

import hashlib
import hmac
import json
from urllib.parse import parse_qsl, urlencode

FUTURE = 60  # seconds: a phone's clock a little ahead is fine, a day ahead is a forged date


class AuthError(Exception):
    """initData that does not prove who is asking."""


def _check_string(fields: dict[str, str]) -> bytes:
    return "\n".join(f"{k}={fields[k]}" for k in sorted(fields) if k != "hash").encode()


def _hash(fields: dict[str, str], bot_token: str) -> str:
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    return hmac.new(secret, _check_string(fields), hashlib.sha256).hexdigest()


def sign_init_data(fields: dict[str, str], bot_token: str) -> str:
    """initData as Telegram would sign it: for tests and a local run, never on a request's path."""
    return urlencode({**fields, "hash": _hash(fields, bot_token)})


def verify_init_data(init_data: str, bot_token: str, *, now: float, max_age: int = 3600) -> int:
    """The Telegram user id initData was signed for; AuthError for anything else."""
    if not init_data.isascii():  # Telegram's is percent-encoded; a raw byte would fail in encode() below
        raise AuthError("not ascii")
    try:
        pairs = parse_qsl(init_data, strict_parsing=True, keep_blank_values=True)
    except ValueError as exc:
        raise AuthError("not a query string") from exc
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise AuthError("a key twice")
    given = fields.get("hash", "")
    if not given or not bot_token or not hmac.compare_digest(given.encode(), _hash(fields, bot_token).encode()):
        raise AuthError("bad signature")
    try:
        signed_at = int(fields["auth_date"])
    except (KeyError, ValueError) as exc:
        raise AuthError("no auth_date") from exc
    if now - signed_at > max_age or signed_at - now > FUTURE:
        raise AuthError("expired")
    try:
        user = json.loads(fields["user"])
    except (KeyError, ValueError) as exc:
        raise AuthError("no user") from exc
    uid = user.get("id") if isinstance(user, dict) else None
    if not isinstance(uid, int) or isinstance(uid, bool):
        raise AuthError("user.id is not a number")
    return uid
