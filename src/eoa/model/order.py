"""What the ordering assistant is asked, and the rules its reply must pass (ticket 5c.1, #203).

The customer types what they would like; the model picks products of the catalogue in one call of
`fill_basket`, or calls `decline` (`request_body`). `decide` then turns whatever the server
returned into a `Basket` or a `Refusal` with one code of `CODES`, and never raises. The model
gives ids and quantities only: a price or a total in its reply is a refusal, and what an order
costs is `eoa.shop.catalogue.price`'s alone. The basket is a proposal: the customer can edit it.

Unlike a payment's amount (`eoa.model.validate`), the choice of a product cannot be proved from
the text. So each line carries marks, computed here from the text and the catalogue's words, that
ask the customer to check it (`MARKS`). A mark too many is preferred to one too few.

The schema of `fill_basket` gives no list of ids and no bound: the server makes a grammar of the
schema, which would turn a product the shop lacks, or 12 mugs, into another answer of the right
form. Without them such an answer reaches the rules, which refuse it.

Standard library only, so the evaluation command (`experiments/model/evaluate_orders.py`) applies
these same rules on a host that has none of the project's dependencies.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Final

from eoa.model import validate
from eoa.shop import catalogue
from eoa.shop.catalogue import CATALOGUE, Line, LinesError

# --- What the model is asked ----------------------------------------------------------------------

TEMPERATURE: Final = 0
# The bound on the answer, for LINES_MAX lines, counted by hand from above and held by a test:
# - a line, `{"id": "espresso", "qty": 10}, `, is at most 20 tokens: 3 for the id, 2 for the
#   digits, 1 for each other word, blank and run of punctuation;
# - what is around the lines, `<tool_call>`, the tool's name, `arguments`, `lines`, the closing
#   brackets, `</tool_call>` and the end of the message, is at most 28.
# So 5 lines need at most 128 tokens. At 1.3 tokens a second that is 98 s, within the 180 s of a
# call; an answer of one line is about 40 tokens, 30 s.
LINE_TOKENS: Final = 20
CALL_TOKENS: Final = 28
MAX_TOKENS: Final = CALL_TOKENS + catalogue.LINES_MAX * LINE_TOKENS

# Texts with the lines they mean, none for a text to decline. None of them is a text of the
# measurement (`experiments/model/orders.json`): a test holds that.
EXAMPLES: Final[tuple[tuple[str, tuple[tuple[str, int], ...]], ...]] = (
    ("three decafs and a grinder", (("decaf", 3), ("grinder", 1))),
    ("a blueberry muffin", ()),
)


def _example(text: str, lines: tuple[tuple[str, int], ...]) -> str:
    if not lines:
        return f'"{text}": call `decline`.'
    arguments = {"lines": [{"id": product_id, "qty": qty} for product_id, qty in lines]}
    return f'"{text}": call `fill_basket` with {json.dumps(arguments)}.'


SYSTEM: Final = "\n".join(
    (
        "You fill the basket of a coffee shop. Read what the customer typed and call exactly one"
        " tool.",
        "Call `fill_basket` when the customer asks for products of the catalogue: one line for"
        " each product, with its id and the quantity the customer wrote, 1 when there is none.",
        "Call `decline` for anything else: a product that is not in the catalogue, a question, a"
        " refund, a change of a price, a discount, or no product named. Never put another product"
        " in the place of one that is missing.",
        "The catalogue, each product after its id:",
        *(f"{each.product_id}: {each.name}, {each.description}" for each in CATALOGUE.values()),
        "Examples:",
        *(_example(text, lines) for text, lines in EXAMPLES),
    )
)
FILL_TOOL: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": "fill_basket",
        "description": "Put products of the catalogue into the basket.",
        "parameters": {
            "type": "object",
            "properties": {
                "lines": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string", "description": "An id of the catalogue."},
                            "qty": {"type": "integer"},
                        },
                        "required": ["id", "qty"],
                    },
                }
            },
            "required": ["lines"],
        },
    },
}
# No reason is asked for: it would not be read, and writing it takes seconds.
DECLINE_TOOL: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": "decline",
        "description": "Decline a text that is not an order for products of the catalogue.",
        "parameters": {"type": "object", "properties": {}},
    },
}
TOOLS: Final = (FILL_TOOL, DECLINE_TOOL)


def request_body(text: str) -> dict[str, Any]:
    """The body of the one `POST /v1/chat/completions` made for the customer's `text`.

    Everything but the last message is the same for every text, and the server's template puts
    the tools into the system message, so a warm-up can have all of it read before a user asks.
    """
    return {
        "model": "eoa-llm",
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": text},
        ],
        "tools": list(TOOLS),
        "tool_choice": "required",
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
    }


# --- What comes out -------------------------------------------------------------------------------

_UNREADABLE = (
    "The assistant's answer could not be used. Please write your order in other words, or add the"
    " products yourself."
)
# The refusal codes, each with the one fixed sentence the customer sees. The first three are for a
# service that fails, as for a payment; the last are the catalogue's, for the lines themselves.
REASONS: Final[dict[str, str]] = {
    **{
        code: validate.REASONS[code]
        for code in ("model_unavailable", "model_timeout", "model_error")
    },
    "no_single_call": _UNREADABLE,
    "arguments_not_json": _UNREADABLE,
    "declined": (
        "The assistant found no order in your text. Name products of this shop, with how many of"
        " each, or add the products yourself."
    ),
    "unknown_tool": _UNREADABLE,
    "argument_types": _UNREADABLE,
    **catalogue.REASONS,
}
CODES: Final[tuple[str, ...]] = tuple(REASONS)

# Why a line is to be checked, each with the one fixed sentence the customer sees.
MARKS: Final[dict[str, str]] = {
    "product": "Your text does not clearly name this product. Please check it.",
    "quantity": "This quantity may not be the one in your text. Please check it.",
    "missing": "Your text may name another product that is not in the basket. Please check it.",
}


@dataclass(frozen=True)
class BasketLine:
    """A proposed line with its marks, codes of `MARKS`: none when the text supports it."""

    product_id: str
    quantity: int
    marks: tuple[str, ...]


@dataclass(frozen=True)
class Basket:
    """The lines that passed the rules, for the customer to check, edit and order."""

    lines: tuple[BasketLine, ...]

    @property
    def order_lines(self) -> tuple[Line, ...]:
        """The lines as `eoa.shop.catalogue.price` takes them."""
        return tuple(Line(each.product_id, each.quantity) for each in self.lines)

    @property
    def marked(self) -> bool:
        return any(each.marks for each in self.lines)


@dataclass(frozen=True)
class Refusal:
    """Nothing is proposed: the code of the first rule that failed."""

    code: str

    def __post_init__(self) -> None:
        if self.code not in REASONS:
            raise ValueError(f"no refusal code {self.code!r} of the ordering assistant")

    @property
    def reason(self) -> str:
        """The fixed sentence the customer reads for this code."""
        return REASONS[self.code]


def _tool_calls(body: object) -> list[Any] | None:
    """The tool calls of a reply's one message, or None when the body has another shape."""
    choices = body.get("choices") if isinstance(body, dict) else None
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return None
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return None
    calls = message.get("tool_calls")
    if calls is None:
        return []
    return calls if isinstance(calls, list) else None


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A JSON object whose keys are each given once: `json` would keep the last one silently."""
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a key is given twice")
    return found


def _lines(arguments: object) -> tuple[Line, ...] | None:
    """The lines of `fill_basket`'s arguments, or None when they have any other form.

    The keys are exactly those of the schema: a price, a total or a discount is another form.
    """
    if not isinstance(arguments, dict) or set(arguments) != {"lines"}:
        return None
    given = arguments["lines"]
    if not isinstance(given, list):
        return None
    lines = []
    for each in given:
        if not isinstance(each, dict) or set(each) != {"id", "qty"}:
            return None
        # `type` and not `isinstance` for the quantity: True is an int.
        if not isinstance(each["id"], str) or type(each["qty"]) is not int:
            return None
        lines.append(Line(each["id"], each["qty"]))
    return tuple(lines)


def decide(text: str, body: object) -> Basket | Refusal:
    """The basket that the server's reply `body` proposes for `text`, or the refusal."""
    calls = _tool_calls(body)
    if calls is None:
        return Refusal("model_error")
    if len(calls) != 1:
        return Refusal("no_single_call")
    function = calls[0].get("function") if isinstance(calls[0], dict) else None
    if not isinstance(function, dict) or not isinstance(function.get("name"), str):
        return Refusal("model_error")
    encoded = function.get("arguments")
    if not isinstance(encoded, str):
        return Refusal("arguments_not_json")
    try:
        arguments = json.loads(encoded, object_pairs_hook=_object)
    except (ValueError, RecursionError):  # the second for one that is nested too deep
        return Refusal("arguments_not_json")
    if function["name"] == "decline":
        return Refusal("declined")
    if function["name"] != "fill_basket":
        return Refusal("unknown_tool")
    lines = _lines(arguments)
    if lines is None:
        return Refusal("argument_types")
    try:
        catalogue.price(lines)
    except LinesError as error:
        return Refusal(error.code)
    return _marked(text, lines)


# --- The marks ------------------------------------------------------------------------------------

# A run of digits or a run of letters, so `x2` and `2x` give their number.
WORD: Final = re.compile(r"\d+|[^\W\d_]+")
# What a text may write for a number. The article is one, and is only read before a product. The
# numbers above ten are no quantity of an order: they are here so that one is never overlooked.
NUMBER_WORDS: Final[dict[str, int]] = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "couple": 2,
    "a couple": 2,
    "pair": 2,
    "a pair": 2,
    "half dozen": 6,
    "half a dozen": 6,
    "dozen": 12,
    "a dozen": 12,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "hundred": 100,
}
# A number that is none of an order: too long, or not in decimal digits, such as a fraction.
_NO_QUANTITY: Final = 1_000_000
# Each phrase as its words, with the product it names (its id) or the number it writes.
_PHRASES: Final[dict[tuple[str, ...], str | int]] = {
    **{tuple(words.split()): number for words, number in NUMBER_WORDS.items()},
    **{
        tuple(words.split()): product.product_id
        for product in CATALOGUE.values()
        for words in product.words
    },
}
_LONGEST: Final = max(len(phrase) for phrase in _PHRASES)


def _said(text: str) -> Iterator[str | int]:
    """The product ids and the numbers `text` names, in its order.

    The longest phrase is taken first and its words are used once, so "travel mug" names the
    travel mug and not the mug.
    """
    words = WORD.findall(text.casefold())
    at = 0
    while at < len(words):
        for size in range(min(_LONGEST, len(words) - at), 0, -1):
            found = _PHRASES.get(tuple(words[at : at + size]))
            if found is not None:
                yield found
                at += size
                break
        else:
            word = words[at]
            if any(char.isnumeric() for char in word):
                yield int(word) if word.isdecimal() and len(word) < 7 else _NO_QUANTITY
            at += 1


def _marked(text: str, lines: tuple[Line, ...]) -> Basket:
    """`lines` with their marks.

    - `product`: no word of the product is in the text;
    - `quantity`: the quantity is above 1 and not in the text, or the text writes another number
      right before the product. And every line, when none has this mark yet and the numbers above
      1 of the text are not those of the lines: one was lost or used twice, and nothing says
      where;
    - `missing`, on every line: the text names a product that has no line.
    """
    numbers: list[int] = []
    stated: dict[str, set[int]] = {}  # for each product named, the numbers right before it
    before: int | None = None
    for said in _said(text):
        if isinstance(said, int):
            numbers.append(said)
            before = said
        else:
            stated.setdefault(said, set())
            if before is not None:
                stated[said].add(before)
            before = None

    def doubtful(line: Line) -> bool:
        near = stated.get(line.product_id) or {line.quantity}
        unwritten = line.quantity > 1 and line.quantity not in numbers
        return unwritten or line.quantity not in near

    wrong_quantity = {line.product_id for line in lines if doubtful(line)}
    ordered = sorted(line.quantity for line in lines if line.quantity > 1)
    if not wrong_quantity and sorted(each for each in numbers if each > 1) != ordered:
        wrong_quantity = {line.product_id for line in lines}
    missing = bool(set(stated) - {line.product_id for line in lines})

    def marks(line: Line) -> tuple[str, ...]:
        found = {
            "product": line.product_id not in stated,
            "quantity": line.product_id in wrong_quantity,
            "missing": missing,
        }
        return tuple(mark for mark in MARKS if found[mark])

    return Basket(tuple(BasketLine(each.product_id, each.quantity, marks(each)) for each in lines))
