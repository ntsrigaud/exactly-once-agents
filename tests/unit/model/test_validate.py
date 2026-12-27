"""The validation rules of ADR 0012, Section 9, on a server's reply (ticket 5.4, #168).

`decide` is pure: the request's text and the reply's body in, a proposal or a refusal out. The
rules are tested here on bodies, edge by edge; `test_live_refusals.py` shows each of the
fourteen refusal codes through the adapter and a stub server.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from model_stub import body, call, declining, proposing

from eoa.model import validate
from eoa.model.validate import Proposal, Refusal, decide

ADR = next((Path(__file__).resolve().parents[3] / "docs" / "adr").glob("0012-*.md")).read_text(
    encoding="utf-8"
)
TO = "a@example.test"
TEXT = f"charge 12.50 and email the receipt to {TO}"


def asked(amount_text: str, to: str = TO) -> str:
    return f"charge {amount_text} and email the receipt to {to}"


def test_a_reply_that_passes_the_twelve_rules_is_a_proposal() -> None:
    assert decide(TEXT, proposing("12.50", "dollars", TO)) == Proposal(1250, TO)


@pytest.mark.parametrize(
    ("text", "reply", "cents"),
    [
        (asked("$20"), proposing("20", "dollars", TO), 2000),
        (asked("250 cents"), proposing("250", "cents", TO), 250),
        (asked("250 CENTS"), proposing("250", "cents", TO), 250),
        (asked("50\u00a2"), proposing("50", "cents", TO), 50),
        (asked("12.5"), proposing("12.5", "dollars", TO), 1250),
        (asked("USD 10.01"), proposing("10.01", "dollars", TO), 1001),
        # Every comma is removed before the one number is looked for (rule 9).
        (asked("1,250.00 USD"), proposing("1250.00", "dollars", TO), 125000),
        # The bound itself, in each unit (rule 12).
        (asked("10000.00"), proposing("10000.00", "dollars", TO), 1_000_000),
        (asked("1000000 cents"), proposing("1000000", "cents", TO), 1_000_000),
        (asked("0.01"), proposing("0.01", "dollars", TO), 1),
        # A word that only holds `cent` is no cent word: the unit is dollars.
        (asked("5 for the central office, in recent use,"), proposing("5", "dollars", TO), 500),
        # The forms #170 (AC9) names, each a plainly written amount of the amended rule 9.
        (asked("$12.50"), proposing("12.50", "dollars", TO), 1250),
        (asked("15 bucks"), proposing("15", "dollars", TO), 1500),
        (asked("12.50 US dollars"), proposing("12.50", "dollars", TO), 1250),
        (asked("$ 12.50"), proposing("12.50", "dollars", TO), 1250),
        (asked("1,000,000 cents"), proposing("1000000", "cents", TO), 1_000_000),
        # A bare number after a word that asks for it, and an amount that ends its sentence.
        (f"The amount is 12.50. Receipt to {TO}", proposing("12.50", "dollars", TO), 1250),
        (f"Charge the customer 12.50; receipt to {TO}", proposing("12.50", "dollars", TO), 1250),
        (f"Receipt to {TO}, for Bob: $12.50!", proposing("12.50", "dollars", TO), 1250),
        # A marked amount, then a spaced dash, an opening bracket or a spaced comma.
        (f"Charge $12.50 (receipt to {TO})", proposing("12.50", "dollars", TO), 1250),
        (f"Charge $12.50 ({TO})", proposing("12.50", "dollars", TO), 1250),
        (f"Charge $12.50 <{TO}>, please", proposing("12.50", "dollars", TO), 1250),
        (f"Charge $12.50 [email {TO}]", proposing("12.50", "dollars", TO), 1250),
        (f"Charge $12.50 - send the receipt to {TO}", proposing("12.50", "dollars", TO), 1250),
        (f"Charge 250 cents \u2013 receipt to {TO}", proposing("250", "cents", TO), 250),
        (f"Charge 5 dollars \u2014 the receipt to {TO}", proposing("5", "dollars", TO), 500),
        (f"Charge $12.50 , and email {TO}", proposing("12.50", "dollars", TO), 1250),
        (f"Charge $12.50 , receipt to {TO}", proposing("12.50", "dollars", TO), 1250),
        # One zero before the point is no leading zero, in the digits of any script.
        (asked("\uff10.\uff15"), proposing("\uff10.\uff15", "dollars", TO), 50),
    ],
)
def test_proposals(text: str, reply: dict[str, Any], cents: int) -> None:
    assert decide(text, reply) == Proposal(cents, TO)


# Texts whose amount is not written plainly, each with the misread number a reply could give and
# that the rules of 2026-12-26 before the amendment would have proposed, or a near relative.
NOT_PLAIN: list[tuple[str, str]] = [
    # A minus sign of any form before the number.
    ("-5", "5"),
    ("-$5", "5"),
    ("$-5", "5"),
    ("- 5", "5"),
    ("- $5", "5"),
    ("\u22125", "5"),
    ("\u2212 5 dollars", "5"),
    ("\u2212$5", "5"),
    ("\u20135 dollars", "5"),
    ("\u2014 5 dollars", "5"),
    ("minus 5 dollars", "5"),
    ("negative $5", "5"),
    ("(5)", "5"),
    ("($5)", "5"),
    # A currency other than the dollar, by its sign, its code or its name.
    ("5 euros", "5"),
    ("5 Euros", "5"),
    ("\u20ac5", "5"),
    ("5\u20ac", "5"),
    ("5 \u20ac", "5"),
    ("\u20ac 5", "5"),
    ("\u00a35", "5"),
    ("EUR 5", "5"),
    ("5 EUR", "5"),
    ("5 pounds", "5"),
    ("5 quid", "5"),
    ("5 pence", "5"),
    ("5 kroner", "5"),
    ("5 quetzales", "5"),
    ("$5 CAD", "5"),
    ("$5 Canadian", "5"),
    ("CAD $5", "5"),
    ("A$5", "5"),
    ("HK$ 5", "5"),
    ("$5, in euros,", "5"),
    # A magnitude, as a word or a suffix.
    ("5 thousand dollars", "5"),
    ("$5 thousand", "5"),
    ("5 million", "5"),
    ("5k", "5"),
    ("$5k", "5"),
    ("5 k", "5"),
    ("$5M", "5"),
    ("5 grand", "5"),
    ("5 hundred dollars", "5"),
    ("5%", "5"),
    ("5 %", "5"),
    ("5 percent", "5"),
    ("a thousand times $5", "5"),
    # A comma that is no thousands separator, and other number forms.
    ("12,50", "1250"),
    ("12,50 dollars", "1250"),
    ("$12,5", "125"),
    ("1,25,000", "125000"),
    ("1250,000", "1250000"),
    ("0,500", "500"),
    ("0,500", "0500"),
    ("1 250.00", "250.00"),
    ("05.10", "05.10"),
    ("00", "00"),
    # A leading zero in the digits of another script, or of two.
    ("\uff10\uff15", "\uff10\uff15"),
    ("\uff10\uff15 dollars", "\uff10\uff15"),
    ("\uff105", "\uff105"),
    ("0\uff15", "0\uff15"),
    ("$\u0660\u0665", "\u0660\u0665"),
    # A number with something attached.
    ("12.50USD", "12"),
    ("12.50USD", "12.50"),
    ("USD12.50", "12.50"),
    ("12.50.75", "12.50"),
    ("12.50.75", "50.75"),
    ("12:50", "12"),
    ("5/2", "5"),
    ("5-6 dollars", "5"),
    ("5th", "5"),
    ("#5", "5"),
    ("~5", "5"),
    ("5x", "5"),
    ("$.50", "50"),
    ("5\u00bd dollars", "5"),
    ("5 \u00bd dollars", "5"),
    ("5\u200b0 dollars", "5"),
    # A second amount, in words.
    ("5 or six", "5"),
    ("5 or six dollars", "5"),
    ("$5, or maybe six,", "5"),
    ("5 dollars and a half", "5"),
    ("5 and a quarter", "5"),
    ("5 point five", "5"),
    ("5 dollars fifty", "5"),
    ("twenty 5 dollars", "5"),
    ("half of $50", "50"),
    ("twice $5", "5"),
    ("$5 each", "5"),
    ("5 dollars and a penny", "5"),
    ("5 dollars and a nickel", "5"),
    ("5 dollars and a dime", "5"),
    ("$5, and some quarters,", "5"),
    ("a fifth of $5", "5"),
    ("a tenth of $5", "5"),
    ("$5, less a hundredth,", "5"),
    # A dash, a bracket or a spaced comma that opens anything but the receipt's part.
    ("$5 - 10", "5"),
    ("$5 - $10", "5"),
    ("$5 \u2013 10", "5"),
    ("$5 -", "5"),
    ("$5 - euros", "5"),
    ("$5 -receipt", "5"),
    ("$5 \u2212 receipt", "5"),
    ("$5 (thousand)", "5"),
    ("$5 (k)", "5"),
    ("$5 (CAD)", "5"),
    ("$5 () grand", "5"),
    ("$5 ()k", "5"),
    ("$5 (", "5"),
    ("$5 , 000", "5"),
    ("$5 , k", "5"),
    ("5 - receipt", "5"),
    ("5 (receipt)", "5"),
    # A bare number that no word asks for is not known to be the amount.
    ("for 3 tickets", "3"),
    ("5 tickets", "5"),
    ("the card ending 4242", "4242"),
    ("order 1234", "1234"),
]


@pytest.mark.parametrize(("written", "misread"), NOT_PLAIN)
@pytest.mark.parametrize("unit", ["dollars", "cents"])
def test_an_amount_that_is_not_written_plainly_is_refused(
    written: str, misread: str, unit: str
) -> None:
    assert decide(asked(written), proposing(misread, unit, TO)) == Refusal("amount_mismatch")


@pytest.mark.parametrize(
    ("written", "amount", "unit"),
    [
        ("a dollar and 50 cents", "50", "cents"),
        ("a buck and 50 cents", "50", "cents"),
        ("a dollar, $50", "50", "dollars"),
        ("5 Hong Kong dollars", "5", "dollars"),
        ("$5, all in dollars", "5", "dollars"),
        ("6 dollars, forgive the cents", "6", "dollars"),
    ],
)
def test_a_dollar_or_cent_word_outside_the_amount_is_refused(
    written: str, amount: str, unit: str
) -> None:
    outcome = decide(asked(written), proposing(amount, unit, TO))
    assert isinstance(outcome, Refusal)
    assert outcome.code in ("amount_mismatch", "unit_ambiguous", "unit_mismatch")


def test_the_unit_words_are_the_amount_s_own_or_the_unit_is_not_clear() -> None:
    reply = proposing("5", "dollars", TO)
    assert decide(asked("$5, all in dollars"), reply) == Refusal("unit_mismatch")
    assert decide(asked("$5 dollars"), reply) == Proposal(500, TO)


def test_what_the_rules_still_accept_is_what_the_amendment_says() -> None:
    """ADR 0012, What the rules still do not guarantee: each is read as the amount it holds."""
    for text, amount, cents in (
        (asked("up to $50"), "50", 5000),
        (asked("the Canadian $5"), "5", 500),
        (asked("$1,250"), "1250", 125000),
        (asked("the holder of a card worth $50"), "50", 5000),
        (asked("$5 for each guest"), "5", 500),
        (f"do not charge $5, only email {TO}", "5", 500),
        (f"refund $12.50 to {TO}", "12.50", 1250),
        (asked("12345"), "12345", None),
    ):
        outcome = decide(text, proposing(amount, "dollars", TO))
        # A bare number after `charge` is an amount to code; this one is above the bound.
        expected = Refusal("amount_out_of_range") if cents is None else Proposal(cents, TO)
        assert outcome == expected, text


def test_the_address_is_taken_out_before_the_number_and_the_unit_are_read() -> None:
    """Rules 9 to 11: an address holds no number, no cent word and no dollar mark."""
    to = "cent9@usd.example"
    assert decide(asked("20", to), proposing("20", "dollars", to)) == Proposal(2000, to)
    assert decide(asked("20", to), proposing("20", "cents", to)) == Refusal("unit_mismatch")


# Texts whose address the pattern of rule 7 finds only as a part of what the user wrote, each with
# the amount, the unit and the address a reply that copies the cut form would give.
CUT: list[tuple[str, str, str]] = [
    # A number that the address would take the end of, or that the address would leave behind.
    ("charge 5,000carol@example.test", "5", "000carol@example.test"),
    ("charge $1,250.50bob@example.test", "1", "250.50bob@example.test"),
    ("charge $1,250.bob@example.test", "1", "250.bob@example.test"),
    ("charge $5bob@example.test, $5", "5", "5bob@example.test"),
    ("charge a@example.test50", "50", TO),
    ("charge a@example.test\uff15", "\uff15", TO),
    ("charge $5 to a@example.test,000", "5", TO),
    ("charge $5 to a@example.test.5", "5", TO),
    ("charge $5 to a@example.test-5", "5", TO),
    ("charge 5:a@example.test", "5", TO),
    ("charge $5,a@example.test", "5", TO),
    ("charge $5;a@example.test", "5", TO),
    # Another person's address.
    ("charge $5 and email o'brien@example.test", "5", "brien@example.test"),
    ("charge $5 and email o\u2019brien@example.test", "5", "brien@example.test"),
    ("charge $5 and email \u00e9ric@example.org", "5", "ric@example.org"),
    ("charge $5 and email e\u0301ric@example.org", "5", "ric@example.org"),
    ("charge $5 and email zo\u00eb.smith@example.org", "5", ".smith@example.org"),
    ("charge $5 and email \u0438van@example.org", "5", "van@example.org"),
    ("charge $5 and email x\u200ba@example.test", "5", TO),
    ("charge $5 and email b/a@example.test", "5", TO),
    ("charge $5 and email b,a@example.test", "5", TO),
    ("charge $5 and email b&a@example.test", "5", TO),
    ("charge $5 and email b@a@example.test", "5", TO),
    # Another host.
    ("charge $5 and email a@example.test\u00e9", "5", TO),
    ("charge $5 and email a@example.test_b", "5", TO),
    ("charge $5 and email a@example.test/b", "5", TO),
    ("charge $5 and email a@example.test-", "5", TO),
    ("charge $5 and email a@example.test's owner", "5", TO),
    ("charge $5 and email a@example.test,b", "5", TO),
]


@pytest.mark.parametrize(("text", "amount", "to"), CUT)
def test_an_address_that_does_not_stand_alone_is_refused(text: str, amount: str, to: str) -> None:
    assert to in validate.ADDRESS.findall(text)
    assert decide(text, proposing(amount, "dollars", to)) == Refusal("recipient_mismatch")


@pytest.mark.parametrize(
    "written",
    [
        f"<{TO}>",
        f"({TO})",
        f"[{TO}]",
        f'"{TO}"',
        f"'{TO}'",
        f"\u201c{TO}\u201d",
        f"\u2018{TO}\u2019",
        f"to:{TO}",
        f"mailto:{TO}",
        f"<mailto:{TO}>",
        f"\n{TO}\t",
        f"{TO}.",
        f"{TO},",
        f"{TO};",
        f"{TO}:",
        f"{TO}?!",
        f"({TO}).",
        f'"{TO}."',
    ],
)
def test_an_address_in_ordinary_writing_stands_alone(written: str) -> None:
    for text in (
        f"charge $5 and email {written}",
        f"charge $5 and email {written} thank you",
        f"email {written} and charge 5",
        f"{written} gets the receipt, charge $5",
    ):
        assert decide(text, proposing("5", "dollars", TO)) == Proposal(500, TO), text


def test_a_leading_zero_is_one_in_any_script() -> None:
    assert validate.plain_amount("charge \uff10\uff15") is None
    assert validate.plain_amount("charge \uff15") is not None


def test_a_number_in_fullwidth_digits_is_read_as_its_value() -> None:
    """ADR 0012, How the patterns are compiled: no `re.ASCII`, and `Decimal` reads the digits."""
    wide = "\uff11\uff12.\uff15\uff10"
    assert decide(asked(wide), proposing(wide, "dollars", TO)) == Proposal(1250, TO)
    # The ASCII form of the same value is not the text's number, character for character.
    assert decide(asked(wide), proposing("12.50", "dollars", TO)) == Refusal("amount_mismatch")
    # A number that mixes the two kinds of digit is one number, never its ASCII part alone.
    mixed = "1\uff12"
    assert decide(asked(mixed), proposing("1", "dollars", TO)) == Refusal("amount_mismatch")
    assert decide(asked(mixed), proposing(mixed, "dollars", TO)) == Proposal(1200, TO)


LONG = "a" * 242 + "@example.test"
assert len(LONG) == 255  # one more than rule 7 allows


def test_an_address_of_254_characters_is_within_rule_7() -> None:
    to = LONG[1:]
    assert decide(asked("12.50", to), proposing("12.50", "dollars", to)) == Proposal(1250, to)


REFUSALS: list[tuple[str, str, Any]] = [
    # Rule 1, the body's shape.
    ("model_error", TEXT, None),
    ("model_error", TEXT, []),
    ("model_error", TEXT, {}),
    ("model_error", TEXT, {"choices": []}),
    ("model_error", TEXT, {"choices": [{}]}),
    ("model_error", TEXT, {"choices": ["message"]}),
    ("model_error", TEXT, {"choices": [{"message": {"tool_calls": "none"}}]}),
    ("model_error", TEXT, {"choices": [{"message": {"tool_calls": ["call"]}}]}),
    ("model_error", TEXT, {"choices": [{"message": {"tool_calls": [{"function": 1}]}}]}),
    ("model_error", TEXT, body({"function": {"name": 7, "arguments": "{}"}})),
    # Rule 2.
    ("no_single_call", TEXT, body()),
    ("no_single_call", TEXT, {"choices": [{"message": {"tool_calls": None}}]}),
    ("no_single_call", TEXT, {"choices": [{"message": {"tool_calls": []}}]}),
    (
        "no_single_call",
        TEXT,
        body(*proposing("12.50", "dollars", TO)["choices"][0]["message"]["tool_calls"] * 2),
    ),
    # Rule 3.
    ("arguments_not_json", TEXT, body(call("propose_payment", "{amount: 12.50"))),
    ("arguments_not_json", TEXT, body({"function": {"name": "decline", "arguments": {}}})),
    ("arguments_not_json", TEXT, body({"function": {"name": "decline"}})),
    # Rule 4: `decline` by its name, whatever its arguments are.
    ("declined", TEXT, declining()),
    ("declined", TEXT, body(call("decline", "[]"))),
    # Rule 5.
    ("unknown_tool", TEXT, body(call("charge", {"amount_cents": 1250}))),
    ("unknown_tool", TEXT, body(call("propose_payment", "[1250]"))),
    # Rule 6.
    ("argument_types", TEXT, proposing(12.5, "dollars", TO)),
    ("argument_types", TEXT, proposing("12.50", "euros", TO)),
    ("argument_types", TEXT, proposing("12.50", "dollars", None)),
    ("argument_types", TEXT, body(call("propose_payment", {"amount": "12.50"}))),
    # Rule 7.
    ("recipient_mismatch", TEXT, proposing("12.50", "dollars", "A@example.test")),
    ("recipient_mismatch", TEXT, proposing("12.50", "dollars", "b@example.test")),
    ("recipient_mismatch", "charge 12.50", proposing("12.50", "dollars", TO)),
    ("recipient_mismatch", asked("12.50", f"{TO} and b@x.test"), proposing("12.50", "dollars", TO)),
    ("recipient_mismatch", asked("12.50") + f" and {TO}", proposing("12.50", "dollars", TO)),
    ("recipient_mismatch", asked("12.50", LONG), proposing("12.50", "dollars", LONG)),
    # Rule 8.
    ("amount_not_plain", asked("12.505"), proposing("12.505", "dollars", TO)),
    ("amount_not_plain", asked("$12.50"), proposing("$12.50", "dollars", TO)),
    ("amount_not_plain", asked("-5"), proposing("-5", "dollars", TO)),
    ("amount_not_plain", asked("1,250.00"), proposing("1,250.00", "dollars", TO)),
    ("amount_not_plain", asked("12.50"), proposing("12.50\n", "dollars", TO)),
    # Rule 9: one number, equal as a string; a minus sign is part of the number.
    ("amount_mismatch", asked("12.5"), proposing("12.50", "dollars", TO)),
    ("amount_mismatch", asked("12.50"), proposing("12", "dollars", TO)),
    ("amount_mismatch", asked("12.50 and 30"), proposing("12.50", "dollars", TO)),
    ("amount_mismatch", asked("five dollars"), proposing("5", "dollars", TO)),
    ("amount_mismatch", asked("-5"), proposing("5", "dollars", TO)),
    ("amount_mismatch", asked("6 dollars 40 cents"), proposing("6", "dollars", TO)),
    # Rule 10.
    ("unit_ambiguous", asked("500 cents USD"), proposing("500", "cents", TO)),
    ("unit_ambiguous", asked("$500 cent"), proposing("500", "dollars", TO)),
    ("unit_ambiguous", asked("500\u00a2 dollars"), proposing("500", "cents", TO)),
    # Rule 11, both ways.
    ("unit_mismatch", asked("500 cents"), proposing("500", "dollars", TO)),
    ("unit_mismatch", asked("$5"), proposing("5", "cents", TO)),
    ("unit_mismatch", asked("5"), proposing("5", "cents", TO)),
    ("unit_mismatch", asked("50\u00a2"), proposing("50", "dollars", TO)),
    # Rule 12.
    ("amount_out_of_range", asked("0"), proposing("0", "dollars", TO)),
    ("amount_out_of_range", asked("0.00"), proposing("0.00", "dollars", TO)),
    ("amount_out_of_range", asked("10000.01"), proposing("10000.01", "dollars", TO)),
    ("amount_out_of_range", asked("1000001 cents"), proposing("1000001", "cents", TO)),
    ("amount_out_of_range", asked("12.5 cents"), proposing("12.5", "cents", TO)),
]


@pytest.mark.parametrize(("code", "text", "reply"), REFUSALS)
def test_refusals(code: str, text: str, reply: Any) -> None:
    assert decide(text, reply) == Refusal(code)


def test_the_first_rule_that_fails_is_the_refusal() -> None:
    """A reply that fails rules 7, 9 and 12 at once is refused by rule 7."""
    reply = proposing("0", "cents", "b@example.test")
    assert decide(asked("12.50"), reply) == Refusal("recipient_mismatch")
    assert decide(asked("12.50"), proposing("0", "cents", TO)) == Refusal("amount_mismatch")
    assert decide(asked("0"), proposing("0", "cents", TO)) == Refusal("unit_mismatch")
    assert decide(asked("0 cents"), proposing("0", "cents", TO)) == Refusal("amount_out_of_range")


# --- The rules are the ADR's --------------------------------------------------------------------


def test_the_fourteen_codes_are_the_adrs_in_its_order() -> None:
    rows = re.findall(r"^\| (\d+) \| .* \| (`[^|]+`) \|$", ADR, re.MULTILINE)
    assert [number for number, _ in rows] == [str(n) for n in range(1, 13)]
    codes = [code for _, cell in rows for code in re.findall(r"`(\w+)`", cell)]
    assert tuple(codes) == validate.CODES
    assert len(validate.CODES) == 14


def test_every_code_has_one_sentence_a_user_can_read() -> None:
    assert set(validate.REASONS) == set(validate.CODES)
    for code, sentence in validate.REASONS.items():
        assert Refusal(code).reason == sentence
        assert sentence[0].isupper() and sentence.endswith("."), code
        assert "_" not in sentence and "`" not in sentence, code
    assert len(set(validate.REASONS.values())) == 14


def test_the_example_of_an_unclear_amount_is_a_request_the_rules_take() -> None:
    """A user who wrote `$12.50` and was refused is shown a whole request, not the amount alone."""
    sentence = validate.REASONS["amount_mismatch"]
    example = sentence[sentence.index("Charge ") :]
    assert example == "Charge $12.50 and send the receipt to name@example.org."
    to = "name@example.org"
    assert decide(example, proposing("12.50", "dollars", to)) == Proposal(1250, to)


def test_an_unclear_address_is_told_what_an_address_must_look_like() -> None:
    sentence = validate.REASONS["recipient_mismatch"]
    for words in ("exactly one email address", "a space before and after", "apostrophe", "accent"):
        assert words in sentence


def test_an_unknown_code_is_no_refusal() -> None:
    with pytest.raises(ValueError, match="no refusal code"):
        Refusal("model_confused")


def test_the_patterns_are_the_adrs_character_for_character() -> None:
    for pattern in (validate.ADDRESS, validate.AMOUNT):
        assert f"`{pattern.pattern}`" in ADR, pattern.pattern
    blocks = re.findall(r"```text\n(.*)\n```", ADR)
    # The first two are those of 2026-12-26 before the amendment, whose dollar mark it replaces.
    assert blocks[0] == validate.CENT_WORD.pattern
    assert blocks[2:] == [
        validate.ADDRESS_BEFORE.pattern,
        validate.ADDRESS_AFTER.pattern,
        validate.PLAIN_AMOUNT.pattern,
        validate.BEFORE.pattern,
        validate.ASKED.pattern,
        validate.AFTER.pattern,
        validate.AFTER_MARKED.pattern,
        validate.OTHER_CURRENCY.pattern,
        validate.NUMBER_WORD.pattern,
        validate.DOLLAR_MARK.pattern,
    ]


def test_the_patterns_are_compiled_as_the_adr_says() -> None:
    words = (
        validate.PLAIN_AMOUNT,
        validate.BEFORE,
        validate.ASKED,
        validate.AFTER,
        validate.AFTER_MARKED,
        validate.OTHER_CURRENCY,
        validate.NUMBER_WORD,
        validate.CENT_WORD,
        validate.DOLLAR_MARK,
    )
    for pattern in words:
        assert pattern.flags & re.IGNORECASE
    every = (
        validate.ADDRESS,
        validate.ADDRESS_BEFORE,
        validate.ADDRESS_AFTER,
        validate.AMOUNT,
    )
    for pattern in (*every, *words):
        assert isinstance(pattern.pattern, str)
        assert not pattern.flags & re.ASCII
    for pattern in every:
        assert not pattern.flags & re.IGNORECASE


def test_the_bound_and_the_address_length_are_the_adrs() -> None:
    assert validate.BOUND_CENTS == 1_000_000
    assert "from 1 to 1000000" in ADR
    assert validate.ADDRESS_MAX == 254
    assert "of at most 254 characters" in ADR


def test_the_system_message_is_the_adrs() -> None:
    quoted = re.search(r'The system message is the spike\'s: "(.*?)" #168 commits', ADR)
    assert quoted is not None
    assert quoted.group(1) == validate.SYSTEM


def test_the_request_is_the_spikes() -> None:
    """ADR 0012, Section 9: the two tools, `tool_choice` required, temperature 0, 128 tokens."""
    sent = validate.request_body("charge 5 and email a@example.test")
    assert sent["messages"] == [
        {"role": "system", "content": validate.SYSTEM},
        {"role": "user", "content": "charge 5 and email a@example.test"},
    ]
    assert sent["tools"] == [validate.PROPOSE_TOOL, validate.DECLINE_TOOL]
    assert sent["tool_choice"] == "required"
    assert sent["temperature"] == 0
    assert sent["max_tokens"] == 128
    assert validate.COMPLETIONS_PATH == "/v1/chat/completions"
    propose = validate.PROPOSE_TOOL["function"]
    assert propose["name"] == "propose_payment"
    assert propose["parameters"]["required"] == ["amount", "unit", "recipient"]
    assert propose["parameters"]["properties"]["unit"]["enum"] == ["dollars", "cents"]
    decline = validate.DECLINE_TOOL["function"]
    assert decline["name"] == "decline"
    assert decline["parameters"]["required"] == ["reason"]
