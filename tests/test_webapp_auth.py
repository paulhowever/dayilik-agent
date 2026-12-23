"""The Mini App's login: Telegram's signed initData. A made-up bot token only."""

from __future__ import annotations

import json
from urllib.parse import urlencode

import pytest

from planner.webapp.auth import AuthError, sign_init_data, verify_init_data

TOKEN = "123456:TEST-not-a-real-token"
NOW = 1_800_000_000.0


def signed(user_id=42, *, token=TOKEN, auth_date=NOW, **extra) -> str:
    return sign_init_data({"user": json.dumps({"id": user_id, "first_name": "T"}), "auth_date": str(int(auth_date)),
                           "query_id": "AAE", **extra}, token)


def test_a_true_signature_gives_the_user_id():
    assert verify_init_data(signed(), TOKEN, now=NOW) == 42
    assert verify_init_data(signed(auth_date=NOW - 3500), TOKEN, now=NOW) == 42
    assert verify_init_data(signed(auth_date=NOW + 30), TOKEN, now=NOW) == 42  # a clock a little ahead


def _tamper_user(data: str) -> str:
    swapped = data.replace("%22id%22%3A+42", "%22id%22%3A+43")
    assert swapped != data
    return swapped


@pytest.mark.parametrize("make", [
    lambda: signed(token="999:another-bot"),  # another bot's token
    lambda: signed(auth_date=NOW - 3601),  # older than an hour
    lambda: signed(auth_date=NOW + 61),  # from the future
    lambda: _tamper_user(signed()),  # user swapped after signing
    lambda: "&".join(p for p in signed().split("&") if not p.startswith("hash=")),  # no hash
    lambda: signed() + "&auth_date=" + str(int(NOW)),  # a key twice
    lambda: sign_init_data({"user": json.dumps({"id": "42"}), "auth_date": str(int(NOW))}, TOKEN),  # id not a number
    lambda: sign_init_data({"user": json.dumps({"id": True}), "auth_date": str(int(NOW))}, TOKEN),
    lambda: sign_init_data({"user": "not json", "auth_date": str(int(NOW))}, TOKEN),
    lambda: sign_init_data({"auth_date": str(int(NOW))}, TOKEN),  # no user
    lambda: sign_init_data({"user": json.dumps({"id": 42})}, TOKEN),  # no auth_date
    lambda: "",
    lambda: "garbage",
    lambda: urlencode({"hash": "zz", "user": "{}"}),
    lambda: urlencode({"hash": "я", "user": "{}"}),  # compare_digest refuses a non-ASCII string
    lambda: "user={}&hash=\udcff",  # a raw byte of the header (aiohttp's surrogateescape)
    lambda: signed() + "&x=\udcff",
])
def test_anything_else_is_an_auth_error(make):
    with pytest.raises(AuthError):
        verify_init_data(make(), TOKEN, now=NOW)


def test_the_hash_is_telegrams_algorithm():
    """secret = HMAC_SHA256(key="WebAppData", msg=token); hash = HMAC_SHA256(secret, sorted k=v lines, no hash)."""
    import hashlib
    import hmac

    fields = {"user": '{"id":7}', "auth_date": "1"}
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, b'auth_date=1\nuser={"id":7}', hashlib.sha256).hexdigest()
    assert f"hash={expected}" in sign_init_data(fields, TOKEN)
