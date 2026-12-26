"""The session token and the forgery value (ADR 0012, Section 3).

A session is an opaque random token, made at login and carried in the cookie `eoa_session`.
The server stores only its SHA-256: the token has 256 random bits, so a fast hash is enough,
and a copy of the table gives no usable session. The forgery value is derived from the token
at each request and stored nowhere.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

COOKIE = "eoa_session"
CSRF_HEADER = "X-EOA-CSRF"
CSRF_MESSAGE = b"eoa-csrf-v1"
# 8 hours from the login, fixed: a request does not extend it.
LIFETIME_S = 8 * 60 * 60
TOKEN_BYTES = 32


def new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_hash(token: str) -> str:
    """What `app_sessions.token_hash` holds for `token`: its SHA-256, in hexadecimal."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def csrf_value(token: str) -> str:
    """The value of the header `X-EOA-CSRF` for the session `token`."""
    return hmac.new(token.encode("utf-8"), CSRF_MESSAGE, hashlib.sha256).hexdigest()


def csrf_matches(token: str, value: str | None) -> bool:
    """Whether `value` is the forgery value of `token`, compared in constant time."""
    if value is None:
        return False
    return hmac.compare_digest(csrf_value(token).encode("utf-8"), value.encode("utf-8"))
