"""The password hash and the rules of a username and a password (ticket 5.3, #167, AC2).

ADR 0012, Section 3: scrypt from the standard library with `n=32768`, `r=8`, `p=1`, `dklen=32`,
`maxmem=67108864` and a salt of 16 bytes, new for each password, stored as
`scrypt$32768$8$1$<salt>$<key>`. The first test is the one the ADR asks of this ticket: the
call with these exact values, in the Python the suite runs on, and the time one hash takes.
"""

from __future__ import annotations

import base64
import hashlib
import threading
import time
from typing import Any

import pytest

from eoa.app import passwords
from eoa.app.passwords import Hasher

PASSWORD = "correct horse battery"


def test_scrypt_takes_the_adr_s_exact_values_and_one_hash_takes_under_a_second(
    capsys: pytest.CaptureFixture[str],
) -> None:
    salt = bytes(range(16))
    started = time.perf_counter()
    key = hashlib.scrypt(
        PASSWORD.encode("utf-8"), salt=salt, n=32768, r=8, p=1, dklen=32, maxmem=67108864
    )
    seconds = time.perf_counter() - started
    with capsys.disabled():
        print(f"\nscrypt n=32768 r=8 p=1 dklen=32 maxmem=67108864: one hash took {seconds:.3f} s")
    assert len(key) == 32
    assert seconds < 1.0, f"one hash took {seconds:.3f} s: ADR 0012 asks to stop and report"


def test_the_module_states_the_adr_s_parameters() -> None:
    assert (passwords.N, passwords.R, passwords.P) == (32768, 8, 1)
    assert (passwords.DKLEN, passwords.MAXMEM, passwords.SALT_BYTES) == (32, 67108864, 16)
    assert passwords.MAX_HASHES == 4


def test_a_hash_has_the_stored_form_with_its_parameters_salt_and_key() -> None:
    stored = Hasher().hash(PASSWORD)
    name, n, r, p, salt, key = stored.split("$")
    assert (name, n, r, p) == ("scrypt", "32768", "8", "1")
    raw_salt = base64.b64decode(salt, validate=True)
    assert len(raw_salt) == 16
    expected = hashlib.scrypt(
        PASSWORD.encode("utf-8"), salt=raw_salt, n=32768, r=8, p=1, dklen=32, maxmem=67108864
    )
    assert base64.b64decode(key, validate=True) == expected
    assert PASSWORD not in stored


def test_each_password_gets_a_salt_of_its_own() -> None:
    hasher = Hasher()
    first, second = hasher.hash(PASSWORD), hasher.hash(PASSWORD)
    assert first.split("$")[4] != second.split("$")[4]
    assert first != second


def test_verification_accepts_the_password_and_refuses_another() -> None:
    hasher = Hasher()
    stored = hasher.hash(PASSWORD)
    assert hasher.verify(PASSWORD, stored) is True
    assert hasher.verify(PASSWORD + "x", stored) is False


def test_verification_uses_the_parameters_stored_with_the_hash() -> None:
    # A hash made with smaller parameters still verifies: they travel with it.
    weak = Hasher(n=1024)
    stored = weak.hash(PASSWORD)
    assert stored.startswith("scrypt$1024$8$1$")
    assert Hasher().verify(PASSWORD, stored) is True


def test_an_unknown_user_costs_one_hash_and_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    real = hashlib.scrypt

    def counted(password: bytes, **kwargs: Any) -> bytes:
        calls.append(1)
        return real(password, **kwargs)

    monkeypatch.setattr(passwords.hashlib, "scrypt", counted)
    hasher = Hasher()
    assert hasher.verify(PASSWORD, None) is False
    assert len(calls) == 1
    # The fixed record is of the stored form, with the ADR's parameters.
    assert passwords.FIXED_RECORD.startswith("scrypt$32768$8$1$")
    assert hasher.verify(PASSWORD, passwords.FIXED_RECORD) is False


@pytest.mark.parametrize(
    "stored",
    ["", "scrypt", "bcrypt$32768$8$1$AAAA$AAAA", "scrypt$x$8$1$AAAA$AAAA", "scrypt$1024$8$1$!$!"],
)
def test_a_stored_value_that_is_not_of_the_form_verifies_nothing(stored: str) -> None:
    assert Hasher().verify(PASSWORD, stored) is False


def test_a_password_that_is_not_utf8_text_is_refused_without_an_error() -> None:
    assert passwords.valid_password("\ud800" * 12) is False
    assert Hasher().verify("\ud800" * 12, Hasher(n=1024).hash(PASSWORD)) is False


@pytest.mark.parametrize("name", ["abc", "a-b_c", "0user", "a" * 32, "user-name_9"])
def test_a_username_of_the_adr_s_form_is_valid(name: str) -> None:
    assert passwords.valid_username(name) is True


@pytest.mark.parametrize(
    "name",
    ["ab", "a" * 33, "Abc", "_abc", "-abc", "a b c", "abc\n", "abc@x", "", None, 123, ["abc"]],
)
def test_any_other_username_is_not(name: object) -> None:
    assert passwords.valid_username(name) is False


@pytest.mark.parametrize("length", [12, 13, 128])
def test_a_password_of_12_to_128_characters_is_valid(length: int) -> None:
    assert passwords.valid_password("p" * length) is True


@pytest.mark.parametrize("value", ["p" * 11, "p" * 129, "", None, 123456789012, ["p" * 12]])
def test_any_other_password_is_not(value: object) -> None:
    assert passwords.valid_password(value) is False


def test_at_most_four_hashes_are_computed_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = threading.Lock()
    running = 0
    most = 0
    entered = threading.Semaphore(0)
    release = threading.Event()

    def slow(password: bytes, **kwargs: Any) -> bytes:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        entered.release()
        release.wait(10)
        with lock:
            running -= 1
        return b"k" * 32

    monkeypatch.setattr(passwords.hashlib, "scrypt", slow)
    hasher = Hasher()
    threads = [threading.Thread(target=hasher.hash, args=(PASSWORD,)) for _ in range(8)]
    for thread in threads:
        thread.start()
    for _ in range(4):
        assert entered.acquire(timeout=10)
    # Four are inside; a fifth does not enter while they are.
    assert entered.acquire(timeout=0.3) is False
    release.set()
    for thread in threads:
        thread.join(timeout=10)
    assert most == 4
