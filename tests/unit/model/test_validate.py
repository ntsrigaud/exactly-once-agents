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
        (asked("5 for the central office, in percent,"), proposing("5", "dollars", TO), 500),
    ],
)
def test_proposals(text: str, reply: dict[str, Any], cents: int) -> None:
    assert decide(text, reply) == Proposal(cents, TO)


def test_the_address_is_taken_out_before_the_number_and_the_unit_are_read() -> None:
    """Rules 9 to 11: an address holds no number, no cent word and no dollar mark."""
    to = "cent9@usd.example"
    assert decide(asked("20", to), proposing("20", "dollars", to)) == Proposal(2000, to)
    assert decide(asked("20", to), proposing("20", "cents", to)) == Refusal("unit_mismatch")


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
    ("recipient_mismatch", asked("12.50") + " and b@example.test", proposing("12.50", "dollars", TO)),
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


def test_an_unknown_code_is_no_refusal() -> None:
    with pytest.raises(ValueError, match="no refusal code"):
        Refusal("model_confused")


def test_the_patterns_are_the_adrs_character_for_character() -> None:
    for pattern in (validate.ADDRESS, validate.AMOUNT, validate.NUMBER):
        assert f"`{pattern.pattern}`" in ADR, pattern.pattern
    blocks = re.findall(r"```text\n(.*)\n```", ADR)
    assert blocks == [validate.CENT_WORD.pattern, validate.DOLLAR_MARK.pattern]


def test_the_patterns_are_compiled_as_the_adr_says() -> None:
    for pattern in (validate.CENT_WORD, validate.DOLLAR_MARK):
        assert pattern.flags & re.IGNORECASE
    every = (validate.ADDRESS, validate.AMOUNT, validate.NUMBER)
    for pattern in (*every, validate.CENT_WORD, validate.DOLLAR_MARK):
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
