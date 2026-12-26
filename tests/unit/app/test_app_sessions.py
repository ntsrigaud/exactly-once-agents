"""The session token, its stored hash and the forgery value (ticket 5.3, #167, AC3).

ADR 0012, Section 3: the token is `secrets.token_urlsafe(32)`, the server stores its SHA-256 in
hexadecimal, the lifetime is 8 hours, and the forgery value is the HMAC-SHA256, in hexadecimal,
with the token as the key, of the bytes `eoa-csrf-v1`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac

from eoa.app import sessions


def test_a_token_is_32_random_bytes_in_url_safe_base64() -> None:
    token = sessions.new_token()
    assert len(base64.urlsafe_b64decode(token + "=")) == 32
    assert len({sessions.new_token() for _ in range(50)}) == 50


def test_the_stored_hash_is_the_token_s_sha256_in_hexadecimal() -> None:
    token = sessions.new_token()
    stored = sessions.token_hash(token)
    assert stored == hashlib.sha256(token.encode("ascii")).hexdigest()
    assert len(stored) == 64
    assert token not in stored


def test_the_forgery_value_is_the_hmac_of_eoa_csrf_v1_under_the_token() -> None:
    token = sessions.new_token()
    expected = hmac.new(token.encode("ascii"), b"eoa-csrf-v1", hashlib.sha256).hexdigest()
    assert sessions.csrf_value(token) == expected
    assert sessions.csrf_value(sessions.new_token()) != expected


def test_the_names_and_the_lifetime_are_the_adr_s() -> None:
    assert sessions.COOKIE == "eoa_session"
    assert sessions.CSRF_HEADER == "X-EOA-CSRF"
    assert sessions.LIFETIME_S == 8 * 60 * 60


def test_a_value_that_is_not_the_forgery_value_is_refused_whatever_its_characters() -> None:
    token = sessions.new_token()
    assert sessions.csrf_matches(token, sessions.csrf_value(token)) is True
    for wrong in ("", "0" * 64, sessions.csrf_value(token)[:-1], "é" * 64, None):
        assert sessions.csrf_matches(token, wrong) is False
    # A cookie value outside ASCII is no token the server made, and nothing fails on it.
    assert sessions.csrf_matches("é", "0" * 64) is False
