"""The consent text, version 2 (ticket 5c.3, #205, AC7; ADR 0013, Section 7).

The code holds the text once, in `eoa.app.consent`, and this test compares it with the block of
the ADR, byte for byte: a change of either alone fails here.
"""

from __future__ import annotations

from pathlib import Path

from eoa.app import consent

ROOT = Path(__file__).resolve().parents[3]
ADR = ROOT / "docs" / "adr" / "0013-the-shop.md"


def section() -> bytes:
    """Section 7 of ADR 0013, Consent, version 2."""
    _, _, rest = ADR.read_bytes().partition(b"\n### 7. Consent, version 2\n")
    return rest.partition(b"\n### ")[0]


def test_the_consent_text_is_adr_0013_s_byte_for_byte() -> None:
    parts = section().split(b"\n```")
    assert len(parts) == 3, "Section 7 must hold one block"
    assert parts[1] == b"text\n" + consent.TEXT.encode("utf-8")


def test_the_version_is_2() -> None:
    assert consent.VERSION == "2"
    assert f"The version is `{consent.VERSION}`.".encode() in section()


def test_the_text_says_what_is_stored_and_when_deletion_is_refused() -> None:
    assert consent.TEXT.endswith("Do you agree to this storage?")
    for phrase in (
        "your username",
        "a one-way hash of your password",
        "the products, their quantities and prices, the total, the times and the email address",
        "What you type to the assistant",
        "Deletion is refused while a payment is running",
    ):
        assert phrase in consent.TEXT
