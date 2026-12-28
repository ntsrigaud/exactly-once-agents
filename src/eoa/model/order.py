"""What the ordering assistant is asked, and the rules its reply must pass (ticket 5c.1, #203).

The customer types what they would like; the model picks products of the catalogue in one call of
`fill_basket`, or calls `decline` (`request_body`). `decide` then turns whatever the server
returned into a `Basket` or a `Refusal` with one code of `CODES`, and never raises. The model
gives ids and quantities only: a price or a total in its reply is a refusal, and what an order
costs is `eoa.shop.catalogue.price`'s alone. The basket is a proposal: the customer can edit it.

The choice of a product cannot be proved from the text. So each line carries marks, computed here
from the text and the catalogue's words, that ask the customer to check it (`MARKS`). A mark too
many is preferred to one too few, but a plain order has none, or customers would learn to pass
over them. What the marks do not see:

- a product the shop lacks beside one it sells, when the model drops it without a word: for "a mug
  and a blueberry muffin" and one mug there is no mark, since the code knows the words of the
  catalogue only. The same holds for a product of the catalogue that is misspelt or in words the
  catalogue does not have;
- a product the text does not want, unless a word of `_DENIALS` stands right before it ("no
  filters", "I don't need any filters"): not in "leave out the filters" or "filters? No";
- a number that is no quantity, when it is the only one near a product: a list with one product a
  line, numbered 1., 2., 3., is read as the quantities 1, 2 and 3, and "dark roast for 4 people"
  is read as 4, so the right reply is marked and the wrong one is not;
- an amount in words outside `NUMBER_WORDS`, or one that adds to another ("a mug, and one more");
- one number meant for a whole list that has commas only: "dark roast, medium roast, 4 bags" is
  read as 1 and 4. `_read` says what is taken for one reading.

And one mark too many: a denial ends at a comma, so for "a mug, no filters, decaf or grinder" the
right reply, one mug, is marked as if the decaf and the grinder were missing.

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

from eoa.shop import catalogue
from eoa.shop.catalogue import CATALOGUE, Line, LinesError

# --- What the model is asked ----------------------------------------------------------------------

COMPLETIONS_PATH: Final = "/v1/chat/completions"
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
# service that fails; the last are the catalogue's, for the lines themselves.
REASONS: Final[dict[str, str]] = {
    "model_unavailable": "The assistant is not available right now. Please try again later.",
    "model_timeout": "The assistant took too long to answer. Please try again.",
    "model_error": "The assistant could not answer. Please try again.",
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
# The same, with a number such as 1.5, 1/2 or 1,000 in one piece, and the characters that part a
# text. Others, a hyphen or a colon among them, part nothing: `sixty-two`, `mugs: 2`.
_TOKEN: Final = re.compile(r"\d+(?:[.,/]\d+)+|\d+|[^\W\d_]+|[,;.!?&+/\n]")
# An amount that is no quantity of an order: not whole, not said exactly, or too long.
_NO_QUANTITY: Final = 1_000_000
# What a text may write for a number. An article is one, and is only read before a product. No
# order has 0, more than 10 or a part of a product: those are here so that an allowed quantity
# in the reply is marked, and `_said` joins them (`sixty two`, `two dozen`). An amount in words
# that are not here is overlooked.
NUMBER_WORDS: Final[dict[str, int]] = {
    "a": 1,
    "an": 1,
    "another": 1,
    "zero": 0,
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
    "pair": 2,
    "pairs": 2,
    "half dozen": 6,
    "half a dozen": 6,
    "dozen": 12,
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
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
    "hundred": 100,
    "thousand": 1000,
    "million": _NO_QUANTITY,
    **dict.fromkeys(("half", "quarter", "few", "several", "dozens", "hundreds"), _NO_QUANTITY),
}
_ARTICLES: Final = frozenset({"a", "an", "another"})
_TENS: Final = frozenset(range(20, 100, 10))
# A number right before one of these is multiplied by it.
_SCALES: Final = frozenset({"pair", "pairs", "dozen", "hundred", "thousand", "million"})
# What takes the next product out of the order, when only words of `_BETWEEN` stand in between.
_DENIALS: Final = frozenset({"no", "not", "without", "except", "don", "dont"})
_BETWEEN: Final = frozenset(
    {
        *("t", "want", "need", "add", "send", "include", "any", "more", "the", "your", "my"),
        *("for", "of", "bag", "bags", "pack", "packs"),
        *(word for each in CATALOGUE.values() for word in each.name.casefold().split()),
    }
)
# `I have no mug, send me one` and `why not a mug` ask for the mug.
_NO_DENIAL_AFTER: Final = frozenset({"have", "has", "had", "got", "ve", "why"})
_JOINS: Final = frozenset({"and", "or", "plus", "&", "+"})
# What parts a text, so that a number belongs to the product on its own side.
_BREAKS: Final = (
    frozenset(",;.!?/\n") | (_JOINS - {"or"}) | _DENIALS | {"but", "with", "also", "then"}
)
_BACK: Final = (["of", "them"], ["of", "these"], ["of", "those"])
_SHARES: Final = frozenset({"each", "apiece"})
# A product with one of these before it is one of its own, whatever number the last one has.
_DETERMINERS: Final = frozenset({"the", "my", "your", "this", "that", "some"})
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


@dataclass(frozen=True)
class _Named:
    """A product the text names; `denied` when it says that it is not wanted."""

    product_id: str
    denied: bool


@dataclass(frozen=True)
class _Number:
    value: int
    article: bool


# What stands between two products: numbers, and the other words as they are.
_Gap = list["_Number | str"]


def _phrase(words: list[str], at: int) -> tuple[str | int | None, int]:
    """The product id or the number that starts at `at`, or None, and how many words it takes.

    The longest phrase is taken first and its words are used once, so "travel mug" names the
    travel mug and not the mug.
    """
    for size in range(min(_LONGEST, len(words) - at), 0, -1):
        found = _PHRASES.get(tuple(words[at : at + size]))
        if found is not None:
            return found, size
    word = words[at]
    if any(char.isnumeric() for char in word):
        return (int(word) if word.isdecimal() and len(word) < 7 else _NO_QUANTITY), 1
    return None, 1


def _said(text: str) -> Iterator[_Named | _Number | str]:
    """The products and the numbers `text` names, and its other words, in its order."""
    words = _TOKEN.findall(text.casefold())
    at = 0
    current = ""  # the product just named: more words of its name do not name it again
    denied = False  # the next product is not wanted
    listed = False  # the last product was not, and an "or" may add another
    while at < len(words):
        word = words[at]
        found, size = _phrase(words, at)
        at += size
        if isinstance(found, str):
            if found != current:
                yield _Named(found, denied)
                current, listed, denied = found, denied, False
            continue
        if found is None:
            before = words[at - 2] if at > 1 else ""
            denied = (
                (word in _DENIALS and before not in _NO_DENIAL_AFTER)
                or (word == "of" and before == "instead")
                or (denied and word in _BETWEEN)
                or (listed and word in ("or", "nor"))
            )
            if word not in _BETWEEN:
                current, listed = "", False
            yield word
            continue
        while word not in _ARTICLES and at < len(words):  # "sixty two", "two dozen"
            more, size = _phrase(words, at)
            if words[at] in _SCALES:
                found = min(found * NUMBER_WORDS[words[at]], _NO_QUANTITY)
            elif found in _TENS and isinstance(more, int) and words[at] not in _ARTICLES:
                found += more
            else:
                break
            at += size
        current, listed = "", False
        yield _Number(found, word in _ARTICLES)


def _sides(gap: _Gap, first: bool, last: bool) -> tuple[int | None, int | None, int | None] | None:
    """The number `gap` gives to the product before it, to the one after it, and to either of
    them; None when it holds more numbers than that.

    `first` and `last` are for what stands before the first product and after the last one.
    """
    numbers: list[tuple[_Number, int, bool]] = []
    part = 0
    for at, said in enumerate(gap):
        if isinstance(said, str):
            part += said in _BREAKS
            continue
        rest = gap[at + 1 :]
        # An article counts right before a product only: not in "2 for a friend, ...".
        if said.article and (last or any(isinstance(x, _Number) or x in _BREAKS for x in rest)):
            continue
        numbers.append((said, part, rest[:2] in _BACK))
    if not numbers:
        return None, None, None
    number, place, back = numbers[0]
    value = number.value
    if len(numbers) == 2 and not first and not last:
        after, its_place, _ = numbers[1]
        return (value, after.value, None) if place < its_place == part else None
    if len(numbers) > 1:
        return None
    if last or (not first and (back or place == 0 < part)):
        return value, None, None
    if first or number.article or place == part > 0:
        return None, value, None
    return None, None, value


@dataclass(frozen=True)
class _Reading:
    """What a text orders: the quantity of each product it names, and those that are `unsure`."""

    quantities: dict[str, int]
    unsure: frozenset[str]
    wanted: frozenset[str]
    denied: frozenset[str]
    numbers: frozenset[int]


def _read(text: str) -> _Reading:
    """The one reading of the text's quantities, or which of them have more than one.

    A number belongs to the product on its own side of a comma, an "and" or another of `_BREAKS`.
    With a break on both sides of it, or none, it goes where the other product has a number of its
    own: `dark x3 medium x2`. If neither has one, both products are unsure. A product with no
    number is 1, but unsure when it is joined by "and" to one with a number above 1: `two bags of
    dark and medium`. A product with two different numbers, or a number too many, makes every
    product unsure: something is off, and nothing says where.
    """
    named: list[_Named] = []
    gaps: list[_Gap] = [[]]
    for said in _said(text):
        if isinstance(said, _Named):
            named.append(said)
            gaps.append([])
        else:
            gaps[-1].append(said)
    counts: list[set[int]] = [set() for _ in named]
    numbers = {each.value for gap in gaps for each in gap if isinstance(each, _Number)}
    values: set[int] = set()  # those that are no stray article
    either: dict[int, int] = {}  # by the place of the product after it
    clear = True
    for at, gap in enumerate(gaps if named else []):
        sides = _sides(gap, at == 0, at == len(named))
        if sides is None:
            clear = False
            continue
        before, after, any_side = sides
        values |= {each for each in sides if each is not None}
        if before is not None:
            counts[at - 1].add(before)
        if after is not None:
            counts[at].add(after)
        if any_side is not None:
            either[at] = any_side
    unsure: set[int] = set()
    shared = any(not _SHARES.isdisjoint(gap) for gap in gaps)  # "2 each of dark and medium"
    if shared:
        clear = clear and len(values) < 2
        counts = [set(values) for _ in named]
    else:
        for at in sorted(either):
            if counts[at - 1]:
                counts[at].add(either.pop(at))
        for at in sorted(either, reverse=True):
            if counts[at]:
                counts[at - 1].add(either.pop(at))
        unsure = {place for at, value in either.items() if value != 1 for place in (at - 1, at)}
        unsure |= _sharing(gaps, counts)
    clear = clear and all(len(each) < 2 for each in counts)

    quantities: dict[str, int] = {}
    doubtful: set[str] = set()
    for at, each in enumerate(named):
        if counts[at]:
            if each.product_id in quantities and not shared:
                doubtful.add(each.product_id)  # "a mug for me and a mug for you"
            quantities[each.product_id] = max(counts[at])
    doubtful |= {named[at].product_id for at in unsure} - set(quantities)
    products = {each.product_id for each in named}
    return _Reading(
        quantities={each: quantities.get(each, 1) for each in products},
        unsure=frozenset(doubtful if clear else products),
        wanted=frozenset(each.product_id for each in named if not each.denied),
        denied=frozenset(each.product_id for each in named if each.denied),
        numbers=frozenset(numbers),
    )


def _sharing(gaps: list[_Gap], counts: list[set[int]]) -> set[int]:
    """The products without a number that may share the one of a product they are joined to."""
    found: set[int] = set()
    start = 0
    for end in range(1, len(counts) + 1):
        if end < len(counts):
            between = gaps[end]
            alone = any(isinstance(x, _Number) or x in _DETERMINERS | _DENIALS for x in between)
            if not alone:
                continue
        joined = any(not _JOINS.isdisjoint(gap) for gap in gaps[start + 1 : end])
        if joined and any(value > 1 for each in counts[start:end] for value in each):
            found |= {at for at in range(start, end) if not counts[at]}
        start = end
    return found


def _marked(text: str, lines: tuple[Line, ...]) -> Basket:
    """`lines` with their marks.

    - `product`: no word of the product is in the text, or the text says that it is not wanted;
    - `quantity`: the quantity is not the one the text gives to the product (`_read`; 1 when it
      gives none), or the text can be read in more than one way;
    - `missing`, on every line: the text names a product that has no line.
    """
    reading = _read(text)
    missing = bool(reading.wanted - {line.product_id for line in lines})

    def marks(line: Line) -> tuple[str, ...]:
        product_id, quantity = line.product_id, line.quantity
        if product_id in reading.quantities:
            right = quantity == reading.quantities[product_id] and product_id not in reading.unsure
        else:
            right = quantity == 1 or quantity in reading.numbers
        found = {
            "product": product_id not in reading.wanted or product_id in reading.denied,
            "quantity": not right,
            "missing": missing,
        }
        return tuple(mark for mark in MARKS if found[mark])

    return Basket(tuple(BasketLine(each.product_id, each.quantity, marks(each)) for each in lines))
