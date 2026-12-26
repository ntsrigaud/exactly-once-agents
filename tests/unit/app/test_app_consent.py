"""The consent text, version 1 (ticket 5.3, #167, AC1; ADR 0012, Section 4).

The code holds the text once, in `eoa.app.consent`, and this test compares it with the ADR,
word for word: a change of either alone fails here.
"""

from __future__ import annotations

from pathlib import Path

from eoa.app import consent

ROOT = Path(__file__).resolve().parents[3]
ADR = ROOT / "docs" / "adr" / "0012-application-accounts-consent-and-live-model.md"
OPENING = "> This application stores personal information about you"


def adr_text() -> str:
    """The one quoted paragraph of ADR 0012 that is the consent text."""
    quoted = [
        line[2:]
        for line in ADR.read_text(encoding="utf-8").splitlines()
        if line.startswith(OPENING)
    ]
    assert len(quoted) == 1, "ADR 0012 must hold the consent text once"
    return quoted[0]


def test_the_consent_text_is_adr_0012_s_word_for_word() -> None:
    assert adr_text() == consent.TEXT


def test_the_version_is_1() -> None:
    assert consent.VERSION == "1"
    assert f"- **The version** is `{consent.VERSION}`." in ADR.read_text(encoding="utf-8")


def test_the_text_says_what_is_stored_and_when_deletion_is_refused() -> None:
    assert consent.TEXT.endswith("Do you agree to this storage?")
    for phrase in (
        "your username",
        "a one-way hash of your password",
        "the email address you typed",
        "deletion is refused while one is still running and for one minute after it ends",
    ):
        assert phrase in consent.TEXT
