"""The consent text, version 3 (tickets 5c.3, #205, and 6c.1, #241, AC7; ADR 0014, Section 8).

The code holds the text once, in `eoa.app.consent`, and this test compares it with the block of
the ADR, byte for byte: a change of either alone fails here. ADR 0013, Section 7, keeps the text
of version 2, from which version 3 differs in one place.
"""

from __future__ import annotations

from pathlib import Path

from eoa.app import consent

RECORDS = Path(__file__).resolve().parents[3] / "docs" / "adr"
BEFORE = b"it stores the products, their quantities and prices,"
NOW = (
    b"it stores the products and the options you choose for them, such as the milk of a drink,"
    b" their quantities and prices,"
)


def section(record: str, title: bytes) -> bytes:
    """A section of a record, from its title to the next one."""
    _, _, rest = (RECORDS / record).read_bytes().partition(b"\n### " + title + b"\n")
    return rest.partition(b"\n### ")[0]


def block(held: bytes) -> bytes:
    parts = held.split(b"\n```")
    assert len(parts) == 3, "the section must hold one block"
    assert parts[1].startswith(b"text\n")
    return parts[1].removeprefix(b"text\n")


def section_now() -> bytes:
    return section("0014-the-cafe.md", b"8. Consent, version 3")


def test_the_consent_text_is_adr_0014_s_byte_for_byte() -> None:
    assert block(section_now()) == consent.TEXT.encode("utf-8")


def test_the_consent_text_is_adr_0013_s_byte_for_byte() -> None:
    """But for the options, the one place that ADR 0014 changes."""
    before = block(section("0013-the-shop.md", b"7. Consent, version 2"))
    assert before.count(BEFORE) == 1
    assert before.replace(BEFORE, NOW) == consent.TEXT.encode("utf-8")


def test_the_version_is_3() -> None:
    assert consent.VERSION == "3"
    assert f"The version is `{consent.VERSION}`.".encode() in section_now()


def test_the_text_says_what_is_stored_and_when_deletion_is_refused() -> None:
    assert consent.TEXT.endswith("Do you agree to this storage?")
    for phrase in (
        "your username",
        "a one-way hash of your password",
        "the options you choose for them, such as the milk of a drink",
        "their quantities and prices, the total, the times and the email address",
        "What you type to the assistant",
        "Deletion is refused while a payment is running",
    ):
        assert phrase in consent.TEXT
