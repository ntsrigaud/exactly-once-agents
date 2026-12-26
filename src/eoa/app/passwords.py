"""Usernames, passwords and the password hash (ADR 0012, Section 3).

The hash is scrypt from the standard library, `hashlib.scrypt` (RFC 7914), with the ADR's
parameters and a salt of its own for each password. The stored form carries the parameters,
`scrypt$<n>$<r>$<p>$<salt>$<key>`, the salt and the key in standard base64, so verification
uses the parameters a hash was made with.

`Hasher` computes at most `MAX_HASHES` hashes at once: each needs about 32 MiB, and the web
container's memory limit counts four of them.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
import threading
from typing import TypeGuard

N = 32768
R = 8
P = 1
DKLEN = 32
MAXMEM = 67108864
SALT_BYTES = 16
MAX_HASHES = 4
SCHEME = "scrypt"

USERNAME = re.compile(r"^[a-z0-9][a-z0-9_-]{2,31}$")
PASSWORD_MIN = 12
PASSWORD_MAX = 128

# What a login for a username that does not exist is verified against: one hash is computed
# all the same, and the answer is that of a wrong password.
FIXED_RECORD = f"{SCHEME}${N}${R}${P}${'A' * 22}==${'A' * 43}="


def valid_username(value: object) -> TypeGuard[str]:
    """Whether `value` is a username: `^[a-z0-9][a-z0-9_-]{2,31}$`, in full."""
    return isinstance(value, str) and USERNAME.fullmatch(value) is not None


def _utf8(password: str) -> bytes | None:
    try:
        return password.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate: not text that UTF-8 can carry
        return None


def valid_password(value: object) -> TypeGuard[str]:
    """Whether `value` is a password: 12 to 128 characters that UTF-8 can carry."""
    return (
        isinstance(value, str)
        and PASSWORD_MIN <= len(value) <= PASSWORD_MAX
        and _utf8(value) is not None
    )


def _parse(stored: str) -> tuple[int, int, int, bytes, bytes] | None:
    """The parameters, the salt and the key of a stored hash; `None` when it is not one."""
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != SCHEME:
        return None
    try:
        n, r, p = (int(part) for part in parts[1:4])
        salt = base64.b64decode(parts[4], validate=True)
        key = base64.b64decode(parts[5], validate=True)
    except (ValueError, binascii.Error):
        return None
    if min(n, r, p) < 1 or not salt or not key:
        return None
    return n, r, p, salt, key


class Hasher:
    """Hashes and verifies passwords, at most `at_once` at a time.

    The defaults are the ADR's. A test may give a smaller `n`: the stored form says which.
    """

    def __init__(self, n: int = N, r: int = R, p: int = P, at_once: int = MAX_HASHES) -> None:
        self.n = n
        self.r = r
        self.p = p
        self._slots = threading.BoundedSemaphore(at_once)

    def _derive(self, password: bytes, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
        with self._slots:
            return hashlib.scrypt(password, salt=salt, n=n, r=r, p=p, dklen=dklen, maxmem=MAXMEM)

    def hash(self, password: str) -> str:
        """The stored form of `password`'s hash, with a new salt."""
        salt = secrets.token_bytes(SALT_BYTES)
        key = self._derive(password.encode("utf-8"), salt, self.n, self.r, self.p, DKLEN)
        encoded = (base64.b64encode(part).decode("ascii") for part in (salt, key))
        return "$".join([SCHEME, str(self.n), str(self.r), str(self.p), *encoded])

    def verify(self, password: str, stored: str | None) -> bool:
        """Whether `password` is the one `stored` was made from.

        One hash is computed in every case: without a stored hash (`None`, an unknown
        username), or with one that is not of the stored form, it is computed against
        `FIXED_RECORD` and the answer is `False`.
        """
        parsed = _parse(stored) if stored is not None else None
        known = parsed is not None
        if parsed is None:
            parsed = _parse(FIXED_RECORD)
            assert parsed is not None, "FIXED_RECORD is of the stored form"
        n, r, p, salt, key = parsed
        data = _utf8(password)
        try:
            derived = self._derive(data if data is not None else b"", salt, n, r, p, len(key))
        except ValueError:  # parameters scrypt refuses: such a record verifies nothing
            return False
        same = hmac.compare_digest(derived, key)
        return same and known and data is not None and stored != FIXED_RECORD
