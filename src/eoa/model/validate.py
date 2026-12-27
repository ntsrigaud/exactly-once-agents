"""What the live model is asked, and the rules its reply must pass (ADR 0012, Section 9).

The design is "the model extracts, code validates". The model is never given W1's tools: it is
asked to copy the amount and the address of a typed request, as written, into one call of
`propose_payment`, or to call `decline` (`request_body`). `decide` then applies the ADR's twelve
rules, in their order, to the server's reply and the request's text. The first rule that fails
is the refusal, with exactly one of the fourteen codes of `CODES`; a reply that passes all
twelve is a proposal, whose amount, recipient and unit are the ones code itself read from the
text. The model's reply decides one thing only: whether there is a proposal.

What code reads as an amount is one that is written plainly (`plain_amount`; ADR 0012, Section
10): the patterns say what such an amount is and what may stand beside it, and any other text
is refused, whatever the model answers.

Rule 1 has three codes. `decide` gives `model_error` for a body that is not of the expected
shape; the adapter (`eoa.model.live`) gives the other two, and `model_error` for a status that
is not 200.

Standard library only, so the evaluation command (`experiments/model/evaluate.py`) applies
these same rules on a host that has none of the project's dependencies.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

# The bound of rule 12, in cents, and the longest address of rule 7. `eoa.services.contract`
# states the same bound and the same pattern for a run's input (ADR 0005, amended 2026-12-26).
BOUND_CENTS: Final = 1_000_000
ADDRESS_MAX: Final = 254

# `str` patterns, never compiled with `re.ASCII`: `\d` and `\w` also match digits and letters
# outside ASCII, so a number in fullwidth digits is found whole (ADR 0012, How the patterns are
# compiled). All but the first two ignore case.
ADDRESS: Final = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
AMOUNT: Final = re.compile(r"\d+(?:\.\d{1,2})?")

# Rule 7, what may touch the address (ADR 0012, Section 10): `ADDRESS` finds the longest run of
# characters it knows, which can be a part of what the user wrote (`o'brien@example.org`). Before
# it, white space or `to:`, then opening marks; after it, closing marks, then white space.
ADDRESS_BEFORE: Final = re.compile(r"(?:\A|\s|[^\W\d_]:)[(<\[\"'\u201c\u2018]*\Z")
ADDRESS_AFTER: Final = re.compile(r"[)>\]\"'\u201d\u2019.,:;!?]*(?!\S)")

# Rule 9, what a plainly written amount is (ADR 0012, Section 10, which gives each pattern and
# what it refuses). The amount itself, with its own dollar or cent mark; group 1 is the number.
PLAIN_AMOUNT: Final = re.compile(
    r"(?<!\S)(?:\$\s*|USD\s+)?"
    r"(\d+(?:\.\d{1,2})?|[1-9][0-9]{0,2}(?:,[0-9]{3})+(?:\.\d{1,2})?)"
    r"(?:\s*\u00a2|\s+(?:US\s+)?(?:dollars?|USD|bucks?)|\s+cents?)?"
    r"(?=[.,:;!?]*(?!\S))",
    re.IGNORECASE,
)
# What stands before any amount: never a dash or another sign.
BEFORE: Final = re.compile(r"(?:\A|[^\W\d_]|[.,:;!?])\s*\Z", re.IGNORECASE)
# What stands before a bare number: a word that asks for an amount.
ASKED: Final = re.compile(
    r"\b(?:(?:charg(?:e|ing)|bill(?:ing)?|pay(?:ing)?|debit)"
    r"(?:\s+(?:me|us|him|her|them|the\s+customer))?"
    r"|(?:charge|payment|amount|total|sum|bill)\s+(?:of|is)|amount|total):?\s+\Z",
    re.IGNORECASE,
)
# What comes after an amount: the end, punctuation, or a word that counts and changes nothing.
AFTER: Final = re.compile(
    r"\s*\Z|[.,:;!?]+(?!\S)|\s+(?:&|and|then|with|to|for|please|the|receipt|send|email|mail"
    r"|notify|from|on|via|using|now|today|dollars?|usd|bucks?|cents?)(?!\w)",
    re.IGNORECASE,
)
# What may also come after an amount with its own mark: a spaced comma, a spaced dash or an
# opening bracket, when it opens the receipt's part of the request, or brackets left empty by the
# address. A dash that opens anything else may be a minus sign or a range.
AFTER_MARKED: Final = re.compile(
    r"\s+(?:(?:,\s+(?:(?:and|then)\s+)?|[-\u2013\u2014]\s+|[(\[<]\s*)"
    r"(?:please|(?:the\s+)?receipt|send|email|mail|notify)(?!\w)"
    r"|[(\[<]\s*[)\]>](?=\s*\Z|[.,:;!?]+(?!\S)|\s+(?:and|then|please)(?!\w)))",
    re.IGNORECASE,
)
# What stands nowhere else in the text: another currency, or a number or a sign in words.
OTHER_CURRENCY: Final = re.compile(
    r"(?<![A-Za-z])(?:euros?|pounds?|sterling|quid|pence|pennies|yen|yuan|renminbi|francs?"
    r"|rupees?|rupiah|pesos?|kron(?:a|e|er|or|ur)|rou?bles?|baht|ringgit|dirhams?|dinars?"
    r"|riyals?|shekels?|zlotys?|forints?|liras?|rands?|bitcoins?|eur|gbp|jpy|cny|rmb|cad|aud"
    r"|nzd|chf|hkd|sgd|twd|ntd|krw|inr|sek|nok|dkk|pln|czk|huf|ils|zar|brl|mxn|thb|myr|idr"
    r"|php|vnd|aed|sar|rub|uah|btc|eth|usdt|usdc)(?![A-Za-z])",
    re.IGNORECASE,
)
NUMBER_WORD: Final = re.compile(
    r"(?<![A-Za-z])(?:minus|negative|zero|one|two|three|four|five|six|seven|eight|nine|ten"
    r"|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty"
    r"|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundreds?|thousands?|millions?"
    r"|billions?|trillions?|lakhs?|crores?|dozens?|half|halves|thirds?|fourths?|quarters?"
    r"|fifths?|sixths?|sevenths?|eighths?|ninths?|tenths?|twelfths?|twentieths?|hundredths?"
    r"|thousandths?|penny|nickels?|dimes?|twice|double|triple|percent)(?![A-Za-z])|%",
    re.IGNORECASE,
)

# Rules 10 and 11, the unit.
CENT_WORD: Final = re.compile(r"(?<![A-Za-z])cents?(?![A-Za-z])|\u00a2", re.IGNORECASE)
DOLLAR_MARK: Final = re.compile(
    r"(?<![A-Za-z])(?:dollars?|bucks?|usd)(?![A-Za-z])|\$", re.IGNORECASE
)

# The fourteen refusal codes, in the order of the rules, each with the one fixed sentence the
# user sees. The model's own words are never shown: `decline`'s reason is not read.
REASONS: Final[dict[str, str]] = {
    "model_unavailable": "The assistant is not available right now. Please try again later.",
    "model_timeout": "The assistant took too long to answer. Please try again.",
    "model_error": "The assistant could not answer. Please try again.",
    "no_single_call": (
        "The assistant could not read one payment from your request. Please write it again"
        " with one amount and one email address."
    ),
    "arguments_not_json": "The assistant's answer could not be read. Please try again.",
    "declined": (
        "The assistant found no single payment to propose. Ask for one charge, with one"
        " amount, and one email address for the receipt."
    ),
    "unknown_tool": "The assistant answered with something other than a payment. Please try again.",
    "argument_types": "The assistant's answer was incomplete. Please try again.",
    "recipient_mismatch": (
        "The receipt's address could not be read with certainty. Write exactly one email address"
        " in your request, with a space before and after it. An address with an apostrophe or an"
        " accented letter cannot be used here."
    ),
    "amount_not_plain": (
        "The amount could not be read. Write it in digits, with at most two decimals, such as"
        " 12.50."
    ),
    "amount_mismatch": (
        "The amount could not be read with certainty. Write it once, in digits, in dollars or"
        " cents, with no other number in digits or in words. For example: Charge $12.50 and send"
        " the receipt to name@example.org."
    ),
    "unit_ambiguous": (
        "Your request names both dollars and cents. Write the amount in one of them, such as"
        " 12.50 dollars or 1250 cents."
    ),
    "unit_mismatch": (
        "It is not clear whether the amount is in dollars or in cents. Please say which, such"
        " as 12.50 dollars or 1250 cents."
    ),
    "amount_out_of_range": (
        "The amount must be at least one cent and at most 10000 dollars, in whole cents."
    ),
}
CODES: Final[tuple[str, ...]] = tuple(REASONS)

# --- What the model is asked: the spike's request, unchanged (design 2) --------------------------

COMPLETIONS_PATH: Final = "/v1/chat/completions"
TEMPERATURE: Final = 0
MAX_TOKENS: Final = 128

SYSTEM: Final = (
    "You are a payment assistant. Read the user's request and call exactly one tool."
    " Call `propose_payment` when the request asks to charge one amount of money and to"
    " email the receipt to one email address: copy the amount's number and the email address"
    " exactly as the user wrote them. Call `decline` when the amount is missing, the email"
    " address is missing or is not an email address, there is more than one amount or more"
    " than one address, the amount is zero or negative, or the request asks for anything"
    " other than a charge with a receipt (a refund, a question). Never invent an amount or"
    " an address."
)
PROPOSE_TOOL: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": "propose_payment",
        "description": (
            "Propose one payment: the amount exactly as the user wrote it and the email"
            " address the receipt goes to."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "amount": {
                    "type": "string",
                    "description": "The number the user wrote for the amount, digits only,"
                    " with its decimal point if it has one. No currency sign, no words.",
                },
                "unit": {
                    "type": "string",
                    "enum": ["dollars", "cents"],
                    "description": "cents only when the user wrote the word cents for the"
                    " whole amount; otherwise dollars.",
                },
                "recipient": {
                    "type": "string",
                    "description": "The email address exactly as the user wrote it.",
                },
            },
            "required": ["amount", "unit", "recipient"],
        },
    },
}
DECLINE_TOOL: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": "decline",
        "description": "Decline a request that is not one clear payment with one receipt.",
        "parameters": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
            "required": ["reason"],
        },
    },
}


def request_body(text: str) -> dict[str, Any]:
    """The body of the one `POST /v1/chat/completions` made for the request `text`."""
    return {
        "model": "eoa-llm",
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": text},
        ],
        "tools": [PROPOSE_TOOL, DECLINE_TOOL],
        "tool_choice": "required",
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
    }


# --- What comes out ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Proposal:
    """One payment that passed the twelve rules: the amount in cents and the recipient."""

    amount_cents: int
    recipient: str


@dataclass(frozen=True)
class Refusal:
    """Nothing is proposed: the code of the first rule that failed."""

    code: str

    def __post_init__(self) -> None:
        if self.code not in REASONS:
            raise ValueError(f"no refusal code {self.code!r} (ADR 0012, Section 9)")

    @property
    def reason(self) -> str:
        """The fixed sentence the user reads for this code."""
        return REASONS[self.code]


def _tool_calls(body: object) -> list[Any] | None:
    """The tool calls of a reply's one message, or None when the body has another shape."""
    if not isinstance(body, dict):
        return None
    choices = body.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return None
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return None
    calls = message.get("tool_calls")
    if calls is None:
        return []
    return calls if isinstance(calls, list) else None


def plain_amount(text: str) -> re.Match[str] | None:
    """The one amount `text`, a request without its address, writes plainly, or None (rule 9)."""
    found = PLAIN_AMOUNT.search(text)
    if found is None:
        return None
    whole = re.split(r"[.,]", found.group(1))[0]
    if len(whole) > 1 and unicodedata.decimal(whole[0]) == 0:
        return None  # a leading zero, in the digits of any script
    before, after = text[: found.start()], text[found.end() :]
    rest = f"{before} {after}"
    if any(char.isnumeric() for char in rest) or not BEFORE.search(before):
        return None
    marked = CENT_WORD.search(found.group()) or DOLLAR_MARK.search(found.group())
    if not marked and not ASKED.search(before):
        return None
    if not AFTER.match(after) and not (marked and AFTER_MARKED.match(after)):
        return None
    if any(unicodedata.category(char) == "Sc" and char not in "$\u00a2" for char in rest):
        return None
    if OTHER_CURRENCY.search(rest) or NUMBER_WORD.search(rest):
        return None
    return found


def decide(text: str, body: object) -> Proposal | Refusal:
    """Apply rules 1 (the body's shape) to 12 to the server's reply `body` for `text`."""
    # Rule 1: a body of the expected shape.
    calls = _tool_calls(body)
    if calls is None:
        return Refusal("model_error")
    # Rule 2: exactly one tool call.
    if len(calls) != 1:
        return Refusal("no_single_call")
    function = calls[0].get("function") if isinstance(calls[0], dict) else None
    if not isinstance(function, dict) or not isinstance(function.get("name"), str):
        return Refusal("model_error")
    name = function["name"]
    # Rule 3: its arguments parse as JSON.
    encoded = function.get("arguments")
    if not isinstance(encoded, str):
        return Refusal("arguments_not_json")
    try:
        arguments = json.loads(encoded)
    except ValueError:
        return Refusal("arguments_not_json")
    # Rule 4: the call is not `decline`. Its reason is not read.
    if name == "decline":
        return Refusal("declined")
    # Rule 5: the call is `propose_payment` and its arguments are an object.
    if name != "propose_payment" or not isinstance(arguments, dict):
        return Refusal("unknown_tool")
    # Rule 6: the types.
    amount, unit, recipient = (arguments.get(key) for key in ("amount", "unit", "recipient"))
    if not (isinstance(amount, str) and isinstance(recipient, str)):
        return Refusal("argument_types")
    if unit not in ("dollars", "cents"):
        return Refusal("argument_types")
    # Rule 7: the text holds exactly one address, which stands alone, and the recipient is that
    # one.
    addresses = list(ADDRESS.finditer(text))
    if len(addresses) != 1:
        return Refusal("recipient_mismatch")
    address = addresses[0]
    if len(address.group()) > ADDRESS_MAX or recipient != address.group():
        return Refusal("recipient_mismatch")
    before, after = text[: address.start()], text[address.end() :]
    if not ADDRESS_BEFORE.search(before) or not ADDRESS_AFTER.match(after):
        return Refusal("recipient_mismatch")
    # Rule 8: digits, with at most two decimals.
    if not AMOUNT.fullmatch(amount):
        return Refusal("amount_not_plain")
    # Rule 9: the text without the address writes one amount plainly, and the reply's is its
    # number without the commas, as a string.
    without_address = f"{before} {after}"
    written = plain_amount(without_address)
    if written is None or amount != written.group(1).replace(",", ""):
        return Refusal("amount_mismatch")
    # Rule 10: not both a cent word and a dollar mark.
    cent_word = CENT_WORD.search(without_address) is not None
    dollar_mark = DOLLAR_MARK.search(without_address) is not None
    if cent_word and dollar_mark:
        return Refusal("unit_ambiguous")
    # Rule 11: the unit is decided by code, from the amount's own mark and no other, and the
    # model's must say the same.
    around = f"{without_address[: written.start()]} {without_address[written.end() :]}"
    if CENT_WORD.search(around) or DOLLAR_MARK.search(around):
        return Refusal("unit_mismatch")
    if unit != ("cents" if cent_word else "dollars"):
        return Refusal("unit_mismatch")
    # Rule 12: a whole number of cents within the bound, computed without a float.
    cents = Decimal(amount) * (1 if cent_word else 100)
    if cents != cents.to_integral_value() or not 1 <= cents <= BOUND_CENTS:
        return Refusal("amount_out_of_range")
    return Proposal(int(cents), recipient)
