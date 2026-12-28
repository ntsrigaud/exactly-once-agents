"""What the café's barista is asked, and the rules its reply must pass (tickets 5c.1, #203, and
6c.2, #242; ADR 0014, Sections 5 and 6).

The customer types what they would like, and the model makes one short call (`request_body`):
`fill_basket` with products of the menu, `find_products` with what the customer is in the mood
for, or `decline`. `decide` then turns whatever the server returned into a `Basket`, a `Choice` of
`eoa.model.wish` or a `Refusal` with one code of `CODES`, and never raises. The model gives ids,
quantities and a milk, or facts and a highest price: a price of a product or a total in its reply
is a refusal, and what an order costs is `eoa.shop.catalogue.price`'s alone. The basket is a
proposal: the customer can edit it.

The highest price of a wish is used only when it stands in the text (`_money`).

The choice of a product cannot be proved from the text. So each line carries marks, computed here
from the text and the menu's words, that ask the customer to check it (`MARKS`). A mark too
many is preferred to one too few, but a plain order has none, or customers would learn to pass
over them. The one exception is a word that names two products, as "decaf" does: unless what was
shown or a word beside it decides, the line is marked and names the other product (`_settled`).
What the marks do not see:

- a product the shop lacks beside one it sells, when the model drops it without a word: for "a mug
  and a blueberry muffin" and one mug there is no mark, since the code knows the words of the
  menu only. The same holds for a product of the menu that is misspelt or in words the menu does
  not have;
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

The schemas give no list of ids or values and no bound: the server makes a grammar of a schema,
which would turn a product the shop lacks, or 12 mugs, into another answer of the right form.
Without them such an answer reaches the rules, which refuse it.

Standard library only, so the evaluation command (`experiments/model/evaluate_orders.py`) applies
these same rules on a host that has none of the project's dependencies.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

from eoa.model import wish as wishes
from eoa.model.wish import Choice
from eoa.shop import catalogue
from eoa.shop.catalogue import DRINKS, GROUPS, MENU, Line, LinesError

# --- What the model is asked ----------------------------------------------------------------------

COMPLETIONS_PATH: Final = "/v1/chat/completions"
TEMPERATURE: Final = 0
# The bound on the answer, for LINES_MAX lines, counted by hand from above and held by a test:
# - a line, `{"id": "espresso", "qty": 10, "milk": "whole"}, `, is at most 28 tokens: 3 for the
#   id, 2 for the digits, 2 for each of `milk` and `whole`, 1 for each other word, blank and run
#   of punctuation;
# - what is around the lines, `<tool_call>`, the tool's name, `arguments`, `lines`, the closing
#   brackets, `</tool_call>` and the end of the message, is at most 28.
# So 5 lines need at most 168 tokens. At 1.3 tokens a second that is 129 s, within the 180 s of a
# call; an answer of one line is about 40 tokens, 30 s, and a wish of two fields is shorter.
LINE_TOKENS: Final = 28
CALL_TOKENS: Final = 28
MAX_TOKENS: Final = CALL_TOKENS + catalogue.LINES_MAX * LINE_TOKENS


@dataclass(frozen=True)
class Example:
    """A text of the prompt with the call it means, and what was shown before it."""

    text: str
    tool: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    shown: tuple[str, ...] = ()


# None of them is a text of the measurement (`experiments/model/`): a test holds that. The wish has
# two fields and no more, since a small model copies what it sees and would fill every one.
EXAMPLES: Final = (
    Example(
        "2 bags of decaf and a mug",
        "fill_basket",
        {"lines": [{"id": "decaf", "qty": 2}, {"id": "mug", "qty": 1}]},
    ),
    Example("something mild under $4", "find_products", {"strength": "mild", "max_price": 4}),
    Example("a muffin", "decline"),
    Example(
        "the second with oat",
        "fill_basket",
        {"lines": [{"id": "chai", "qty": 1, "milk": "oat"}]},
        shown=("mint", "chai"),
    ),
)


def _places(shown: Sequence[str]) -> str:
    return ", ".join(f"{place}. {each}" for place, each in enumerate(shown, 1))


def _typed(text: str, shown: Sequence[str]) -> str:
    """The last message: the text alone, or after the products that the page has just shown."""
    if not shown:
        return text
    return f"The customer was just shown: {_places(shown)}.\nThe customer typed: {text}"


def _example(example: Example) -> str:
    text = f'"{example.text}"'
    if example.shown:
        text = f"Shown {_places(example.shown)}: {text}"
    given = f" {json.dumps(example.arguments)}" if example.arguments else ""
    return f"{text}: {example.tool}{given}"


# The groups as the prompt names them: beans and drinks have like names, so it says which come by
# the bag.
_HEADINGS: Final = {
    "coffee": "Coffee drinks",
    "tea": "Tea and other drinks",
    "bakery": "Bakery",
    "beans": "Coffee bags and gear",
}

SYSTEM: Final = "\n".join(
    (
        "You are a barista. Call one tool for the customer:",
        "fill_basket for products of the menu: a line each, with id and quantity, 1 if not said.",
        "find_products for a wish that names no product. Give only the fields they speak of.",
        "decline for anything else: products not on the menu, questions, refunds, discounts, price"
        " changes, no wish. Never replace a missing product.",
        "Menu:",
        *(
            line
            for group in GROUPS
            for line in (
                f"{_HEADINGS[group]}:",
                *(
                    f"{each.product_id}: {each.name}"
                    for each in MENU.values()
                    if each.group == group
                ),
            )
        ),
        "Examples:",
        *(_example(each) for each in EXAMPLES),
    )
)
FILL_TOOL: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": "fill_basket",
        "description": "Order.",
        "parameters": {
            "type": "object",
            "properties": {
                "lines": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "qty": {"type": "integer"},
                            "milk": {
                                "type": "string",
                                "description": "whole, oat or none, if named",
                            },
                        },
                        "required": ["id", "qty"],
                    },
                }
            },
            "required": ["lines"],
        },
    },
}
# The values stand in one description, since a description for each field costs 20 tokens more.
FIND_TOOL: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": "find_products",
        "description": "; ".join(
            f"{name}: {', '.join(values)}" for name, values in wishes.VALUES.items()
        ),
        "parameters": {
            "type": "object",
            "properties": {
                **{name: {"type": "string"} for name in wishes.VALUES},
                "max_price": {"type": "number"},
            },
        },
    },
}
# No reason is asked for: it would not be read, and writing it takes seconds.
DECLINE_TOOL: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": "decline",
        "description": "Refuse.",
        "parameters": {"type": "object", "properties": {}},
    },
}
TOOLS: Final = (FILL_TOOL, FIND_TOOL, DECLINE_TOOL)


def request_body(text: str, shown: Sequence[str] = ()) -> dict[str, Any]:
    """The body of the one `POST /v1/chat/completions` made for the customer's `text`, typed after
    the page has `shown` these products.

    Everything but the last message is the same for every text, and the server's template puts
    the tools into the system message, so a warm-up can have all of it read before a user asks.
    """
    return {
        "model": "eoa-llm",
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": _typed(text, shown)},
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
# service that fails; the last are the menu's, for the lines themselves.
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
    "empty_wish": (
        "Please say a little more: hot or iced, mild or strong, sweet or not, or a highest price."
    ),
    **catalogue.REASONS,
}
CODES: Final[tuple[str, ...]] = tuple(REASONS)

# Why a line, or with `price` a wish, is to be checked, each with the one fixed sentence the
# customer sees.
MARKS: Final[dict[str, str]] = {
    "product": "Your text does not clearly name this product. Please check it.",
    "quantity": "This quantity may not be the one in your text. Please check it.",
    "missing": "Your text may name another product that is not in the basket. Please check it.",
    "which": "Your text may mean another product with this name. Please check it.",
    "milk": "The milk may not be the one you asked for. Please check it.",
    "price": (
        "The highest price in your text may not have been understood, so none was used. Please"
        " check it."
    ),
}


@dataclass(frozen=True)
class BasketLine:
    """A proposed line with its marks, codes of `MARKS`: none when the text supports it.

    `others` are the products that the text's word may also mean, with the mark `which`.
    """

    product_id: str
    quantity: int
    marks: tuple[str, ...]
    option_id: str | None = None
    others: tuple[str, ...] = ()


@dataclass(frozen=True)
class Basket:
    """The lines that passed the rules, for the customer to check, edit and order."""

    lines: tuple[BasketLine, ...]

    @property
    def order_lines(self) -> tuple[Line, ...]:
        """The lines as `eoa.shop.catalogue.price` takes them."""
        return tuple(Line(each.product_id, each.quantity, each.option_id) for each in self.lines)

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

    The keys are exactly those of the schema: a price, a total or a discount is another form. The
    milk may be left out, and `none` is no option of a product that has none.
    """
    if not isinstance(arguments, dict) or set(arguments) != {"lines"}:
        return None
    given = arguments["lines"]
    if not isinstance(given, list):
        return None
    lines = []
    for each in given:
        if not isinstance(each, dict) or set(each) - {"milk"} != {"id", "qty"}:
            return None
        # `type` and not `isinstance` for the quantity: True is an int.
        if not isinstance(each["id"], str) or type(each["qty"]) is not int:
            return None
        milk = each.get("milk")
        if "milk" in each and not isinstance(milk, str):
            return None
        product = MENU.get(each["id"])
        if milk == "none" and product is not None and not product.options:
            milk = None
        lines.append(Line(each["id"], each["qty"], milk))
    return tuple(lines)


def _chosen(text: str, arguments: object) -> Choice | Refusal:
    """The products for the wish that `find_products` was called with.

    A highest price that does not stand in the text is not applied. It is marked, and so is an
    amount of money in the text that the call does not have.
    """
    wish = wishes.of_call(arguments)
    if wish is None:
        return Refusal("argument_types")
    money, numbers = _money(text)
    marked = bool(money)
    if wish.max_cents is not None:
        marked = wish.max_cents not in (money or numbers)
        if marked:
            wish = replace(wish, max_cents=None)
    if not wish.asked:
        return Refusal("empty_wish")
    return replace(wishes.choose(wish), marks=("price",) if marked else ())


def decide(text: str, body: object, shown: Sequence[str] = ()) -> Basket | Choice | Refusal:
    """What the server's reply `body` gives for `text`, typed after the page has `shown` these
    products: a basket, products chosen for a wish, or the refusal."""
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
    if function["name"] == "find_products":
        return _chosen(text, arguments)
    if function["name"] != "fill_basket":
        return Refusal("unknown_tool")
    lines = _lines(arguments)
    if lines is None:
        return Refusal("argument_types")
    try:
        catalogue.price(lines)
    except LinesError as error:
        return Refusal(error.code)
    return _marked(text, lines, shown)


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
        *(word for each in MENU.values() for word in each.name.casefold().split()),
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
# Words for the milk that the shop calls whole, when "milk" follows; and kinds it does not have.
_WHOLE_MILKS: Final = frozenset(
    {"whole", "regular", "normal", "ordinary", "standard", "full", "cow", "cows"}
)
_OTHER_MILKS: Final = frozenset(
    {"soy", "soya", "almond", "coconut", "rice", "skim", "skimmed", "semi", "lactose"}
)
_MILK_KINDS: Final = (
    _WHOLE_MILKS | _OTHER_MILKS | {"oat", "dairy", "fat", "cream", "free", "s"}  # "cow's milk"
)
# "A flat white and a chai, both with oat milk".
_ALL: Final = frozenset({"both", "all", "each"})
# The places of the products shown, as a follow-up names them.
_PLACES: Final = {"first": 0, "second": 1, "third": 2, "last": -1}
_SHORT_PLACES: Final = {"1st": 0, "2nd": 1, "3rd": 2}
# Words beside a name of two products that tell the beans from the drink. "ground", "shot" and
# "shots" name a product themselves, and tell only when they stand right beside such a name.
_BAG: Final = frozenset(
    {"bag", "bags", "pack", "packs", "bean", "beans", "roast", "grind", "ground"}
)
_DRINK: Final = frozenset({"cup", "cups", "shot", "shots", "drink", "drinks", "hot", "iced"})
_BESIDE: Final = frozenset({"ground", "shot", "shots"})
# What may follow a "hot" that is said of a product before it: any other word is what is hot.
_AFTER_HOT: Final = frozenset({"", "or", "please", "thanks", "ones"})


def _names() -> dict[tuple[str, ...], tuple[str, ...]]:
    """Each name, word and phrase of the menu, as its words, with the products it names."""
    found: dict[tuple[str, ...], tuple[str, ...]] = {}
    for product in MENU.values():
        for phrase in dict.fromkeys((product.name.casefold(), *product.words)):
            words = tuple(phrase.split())
            found[words] = (*found.get(words, ()), product.product_id)
    return found


# Each phrase as its words, with the products it names (their ids) or the number it writes.
_PHRASES: Final[dict[tuple[str, ...], tuple[str, ...] | int]] = {
    **{tuple(words.split()): number for words, number in NUMBER_WORDS.items()},
    **_names(),
}
_LONGEST: Final = max(len(phrase) for phrase in _PHRASES)


@dataclass(frozen=True)
class _Named:
    """What the text names: one product, or several when its word can mean each of them. `denied`
    when the text says that it is not wanted."""

    ids: tuple[str, ...]
    denied: bool


@dataclass(frozen=True)
class _Number:
    value: int
    article: bool


# What stands between two products: numbers, and the other words as they are.
_Gap = list["_Number | str"]


def _place(words: list[str], at: int, shown: Sequence[str]) -> tuple[str | None, int]:
    """The product shown that is named by its place at `at` ("the first", "second one", "the
    3rd"), or None, and how many words that takes."""
    short = "".join(words[at : at + 2])
    size = 2 if short in _SHORT_PLACES else 1
    place = _SHORT_PLACES.get(short, _PLACES.get(words[at]))
    if place is None or place >= len(shown) or not shown:
        return None, 1
    after = words[at + size] if at + size < len(words) else ""
    if after in ("one", "ones"):
        return shown[place], size + 1
    # Neither "wait a second" nor "the first two".
    counted = bool(after) and isinstance(_phrase(words, at + size)[0], int)
    if (counted and after not in _ARTICLES) or (size == 1 and words[at - 1 : at] != ["the"]):
        return None, 1
    return shown[place], size


def _of_group(ids: tuple[str, ...], bag: bool) -> tuple[str, ...]:
    """Those of `ids` that are beans, or those that are drinks."""
    return tuple(each for each in ids if (MENU[each].group not in DRINKS) == bag)


def _one_name(first: tuple[str, ...], words: str, then: tuple[str, ...]) -> tuple[str, ...]:
    """The products that two names right after one another mean together, as "lantern dark" and
    "decaf latte" do; none when they are the names of different products.

    `words` is the name that tells beans from drinks when it is one of `_BESIDE`.
    """
    both = tuple(each for each in first if each in then)
    if both or words not in _BESIDE:
        return both
    for several in (first, then):
        told = _of_group(several, words == "ground")
        if 0 < len(told) < len(several):
            return told
    return ()


def _phrase(words: list[str], at: int) -> tuple[tuple[str, ...] | int | None, int]:
    """The product ids or the number that starts at `at`, or None, and how many words it takes.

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


def _amount(words: list[str], at: int) -> tuple[int, int] | None:
    """The number that starts at `at` and where it ends, with the words that make one number
    together ("sixty two", "two dozen"); None when no number starts there."""
    found, size = _phrase(words, at)
    if not isinstance(found, int):
        return None
    end = at + size
    while words[at] not in _ARTICLES and end < len(words):
        more, size = _phrase(words, end)
        if words[end] in _SCALES:
            found = min(found * NUMBER_WORDS[words[end]], _NO_QUANTITY)
        elif found in _TENS and isinstance(more, int) and words[end] not in _ARTICLES:
            found += more
        else:
            break
        end += size
    return found, end


def _said(text: str, shown: Sequence[str]) -> list[_Named | _Number | str]:
    """The products and the numbers `text` names, and its other words, in its order."""
    words = _TOKEN.findall(text.casefold())
    said: list[_Named | _Number | str] = []
    at = 0
    # The place in `said` of the product just named, while more words of its name may follow: they
    # do not name it again, and can tell which of two it is.
    current: int | None = None
    name = ""  # the words that named it
    denied = False  # the next product is not wanted
    listed = False  # the last product was not, and an "or" may add another
    while at < len(words):
        word = words[at]
        place, size = _place(words, at, shown)
        found: tuple[str, ...] | int | None = None if place is None else (place,)
        if found is None:
            found, size = _phrase(words, at)
        amount = _amount(words, at)
        if isinstance(found, tuple):
            before_it, name = name, " ".join(words[at : at + size])
            at += size
            last = None if current is None else said[current]
            if current is not None and isinstance(last, _Named):
                beside = said[current + 1 :] in ([], ["of"])  # "ground decaf", "a shot of decaf"
                tells = name if name in _BESIDE else before_it
                together = _one_name(last.ids, tells if beside else "", found)
                if together:
                    said[current] = replace(last, ids=together)
                    continue
            said.append(_Named(found, denied))
            current, listed, denied = len(said) - 1, denied, False
            continue
        at += size
        if found is None:
            before = words[at - 2] if at > 1 else ""
            denied = (
                (word in _DENIALS and before not in _NO_DENIAL_AFTER)
                or (word == "of" and before == "instead")
                or (denied and word in _BETWEEN)
                or (listed and word in ("or", "nor"))
            )
            if word not in _BETWEEN:
                current, listed = None, False
            said.append(word)
            continue
        if amount is not None:
            found, at = amount
        current, listed = None, False
        said.append(_Number(found, word in _ARTICLES))
    return said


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


def _denied_milk(before: _Gap) -> bool:
    """Whether the words before a milk say that it is not wanted: "no", "I don't want any"."""
    for said in reversed(before):
        if isinstance(said, _Number) or said not in _BETWEEN:
            return isinstance(said, str) and (said in _DENIALS or said == "hold")
    return False


def _milk(gap: _Gap, at: int) -> str | None:
    """The milk that the word at `at` names: an option's id, `other` for one the shop does not
    have or that nobody can be sure of, or None when it is no milk."""
    word = gap[at]
    then = gap[at + 1] if at + 1 < len(gap) else ""
    denied = _denied_milk(gap[:at])
    if word in ("milk", "milks"):
        if at and gap[at - 1] in _MILK_KINDS:
            return None  # its kind was read with the word before it
        return "none" if denied or then == "free" else "whole"
    if word in ("oat", "oatmilk"):
        return "other" if denied else "oat"
    if word == "dairy":
        return "other" if denied or then == "free" else "whole"
    if word in _OTHER_MILKS:
        return "other"
    plain = word in _WHOLE_MILKS and then in ("milk", "fat", "cream")
    if plain or (word == "whole" and then not in ("bean", "beans")):
        return "other" if denied else "whole"
    return None


def _milks(gaps: list[_Gap]) -> list[set[str]]:
    """The milks that the text names for each product, by the place of the product.

    A milk after "with" or "without", or before a break, belongs to the product before it, and one
    right before a product to that product: "an oat flat white, a chai with whole milk". After
    "both" or "all" it belongs to every one.
    """
    found: list[set[str]] = [set() for _ in gaps[1:]]
    for place, gap in enumerate(gaps if found else []):
        breaks = [at for at, said in enumerate(gap) if said in _BREAKS]
        for at in range(len(gap)):
            milk = _milk(gap, at)
            if milk is None:
                continue
            before = [each for each in breaks if each < at]
            after_with = bool(before) and gap[before[-1]] in _DENIALS | {"with"}
            back = after_with or len(before) < len(breaks)
            if not breaks:
                back = gap[at + 1 :] not in ([], ["milk"])
            if any(said in _ALL for said in gap[:at]):
                for each in found:
                    each.add(milk)
            elif place == len(found) or (place and back):
                found[place - 1].add(milk)
            else:
                found[place].add(milk)
    return found


def _of_another(gap: _Gap, at: int, between: _Gap) -> bool:
    """Whether the word at `at`, which a break parts from its product by the words `between`, is
    said of something else: "and a cup", "a hot chocolate", "a cup of cocoa". Not in "a decaf, hot
    please" and "a decaf, a bag of it"."""
    if not _JOINS.isdisjoint(between):
        return True
    then = gap[at + 1 : at + 3]
    if gap[at] in ("hot", "iced"):
        after = then[0] if then else ""
        return isinstance(after, str) and after not in _BREAKS | _BAG | _DRINK | _AFTER_HOT
    return then[:1] == ["of"] and then not in (["of", "it"], ["of", "that"], *_BACK)


def _groups(gaps: list[_Gap]) -> list[set[bool]]:
    """What the words beside each product say of it, by its place: True for the beans, False for
    the drink. A word belongs to the product on its own side of a break. With no break between two
    products it goes to the one before it, but for "hot decaf" and "bag of decaf". One that a break
    parts from every product tells only when it is said of nothing else (`_of_another`)."""
    found: list[set[bool]] = [set() for _ in gaps[1:]]
    for place, gap in enumerate(gaps if found else []):
        breaks = [at for at, said in enumerate(gap) if said in _BREAKS]
        for at, said in enumerate(gap):
            if said not in _BAG and said not in _DRINK:
                continue
            beside_next = place < len(found) and (not breaks or at > breaks[-1])
            beside_last = place > 0 and (not breaks or at < breaks[0])
            if not (beside_next or beside_last):
                between = gap[breaks[0] : at] if place else gap[at + 1 :]
                if _of_another(gap, at, between):
                    continue
            if breaks:
                forward = at > breaks[-1]
            else:
                forward = said in ("hot", "iced") or gap[at + 1 : at + 2] == ["of"]
            to = place if place < len(found) and (forward or not place) else place - 1
            found[to].add(said in _BAG)
    return found


def _settled(
    named: list[_Named], gaps: list[_Gap], shown: Sequence[str], given: Sequence[str]
) -> tuple[list[str], dict[str, tuple[str, ...]]]:
    """One product for each name, and for those that stay open the others it may mean.

    ADR 0014, Section 6: a name of two products means the one that was shown, or else the one that
    a word beside it tells. Otherwise nobody can know: it is read as the one of the lines `given`
    that no other name means, so the line can be marked, or as the first when there is no line.
    """
    ids = []
    for each, milks, groups in zip(named, _milks(gaps), _groups(gaps)):  # noqa: B905 (Python 3.9)
        left = tuple(one for one in each.ids if one in shown)
        if len(left) != 1:
            groups = groups | ({False} if milks else set())
            left = _of_group(each.ids, True in groups) if len(groups) == 1 else ()
        ids.append(left if len(left) == 1 else each.ids)
    used = {each[0] for each in ids if len(each) == 1}
    found: list[str] = []
    others: dict[str, tuple[str, ...]] = {}
    for may_be, name in zip(ids, named):  # noqa: B905
        product_id = may_be[0]
        if len(may_be) > 1:
            lines = [one for one in may_be if one in given]
            free = [one for one in lines if one not in used]
            product_id = (free or lines or may_be)[0]
            used.add(product_id)
            if not name.denied:
                others[product_id] = tuple(one for one in may_be if one != product_id)
        found.append(product_id)
    return found, others


@dataclass(frozen=True)
class _Reading:
    """What a text orders. `said` has for each product, each time it is named, its quantity and
    its milks; `unsure` are the products whose quantity can be read in more than one way, and
    `repeated` those that are named with one more than once."""

    said: dict[str, list[tuple[int | None, frozenset[str]]]]
    unsure: frozenset[str]
    repeated: frozenset[str]
    wanted: frozenset[str]
    denied: frozenset[str]
    others: dict[str, tuple[str, ...]]
    numbers: frozenset[int]
    milks: frozenset[str]


def _read(text: str, shown: Sequence[str], given: Sequence[str]) -> _Reading:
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
    for said in _said(text, shown):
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

    ids, others = _settled(named, gaps, shown, given)
    milks = _milks(gaps)
    products: dict[str, list[tuple[int | None, frozenset[str]]]] = {each: [] for each in ids}
    counted: set[str] = set()
    repeated: set[str] = set()
    for at, product_id in enumerate(ids):
        if counts[at] and product_id in counted and not shared:
            repeated.add(product_id)  # "a mug for me and a mug for you"
        if counts[at]:
            counted.add(product_id)
        count = max(counts[at]) if counts[at] else None
        products[product_id].append((count, frozenset(milks[at])))
    return _Reading(
        said=products,
        unsure=frozenset({ids[at] for at in unsure} - counted if clear else products),
        repeated=frozenset(repeated),
        wanted=frozenset(one for one, each in zip(ids, named) if not each.denied),  # noqa: B905
        denied=frozenset(one for one, each in zip(ids, named) if each.denied),  # noqa: B905
        others=others,
        numbers=frozenset(numbers),
        milks=frozenset(
            milk
            for gap in gaps
            for milk in (_milk(gap, at) for at in range(len(gap)))
            if milk is not None
        ),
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


def _right(reading: _Reading, product_id: str, lines: list[tuple[int, str]]) -> tuple[bool, bool]:
    """Whether the quantities, and whether the milks, of a product's lines are the text's. A line
    is its quantity and its milk, which is empty for a product without options."""
    options = MENU[product_id].options
    default = options[0].option_id if options else ""
    said = reading.said.get(product_id)
    if said is None:
        numbers = reading.numbers | {1}
        milks = reading.milks if options else frozenset()
        return (
            all(quantity in numbers for quantity, _ in lines),
            all(milks <= {milk} and (milks or milk == default) for _, milk in lines),
        )
    if len(lines) == 1:
        ((quantity, milk),) = lines
        named = {milk for _, milks in said for milk in milks}
        if MENU[product_id].facts.milk == "no":  # "an espresso without milk" is what it is
            named.discard("none")
        return (
            quantity == max((count for count, _ in said if count is not None), default=1)
            and product_id not in reading.unsure | reading.repeated,
            (named or {default}) == {milk},
        )
    # The same drink with another milk is another line, so each is named on its own.
    asked = [
        (1 if count is None else count, "+".join(sorted(milks)) or default) for count, milks in said
    ]
    return (
        sorted(count for count, _ in asked) == sorted(quantity for quantity, _ in lines)
        and product_id not in reading.unsure,
        sorted(asked) == sorted(lines),
    )


def _marked(text: str, lines: tuple[Line, ...], shown: Sequence[str]) -> Basket:
    """`lines` with their marks and with the default of each option that was not given.

    - `product`: no word of the product is in the text, or the text says that it is not wanted;
    - `quantity`: the quantity is not the one the text gives to the product (`_read`; 1 when it
      gives none), or the text can be read in more than one way;
    - `missing`, on every line: the text names a product that has no line;
    - `which`: the text's word names another product too (`_settled`);
    - `milk`: the milk is not the one the text gives to the product, the default when it gives
      none.
    """
    reading = _read(text, shown, [line.product_id for line in lines])
    missing = bool(reading.wanted - {line.product_id for line in lines})
    options = [catalogue.option_of(MENU[line.product_id], line.option_id) for line in lines]
    made: dict[str, list[tuple[int, str]]] = {}
    for line, option in zip(lines, options):  # noqa: B905
        made.setdefault(line.product_id, []).append(
            (line.quantity, option.option_id if option else "")
        )
    found = []
    for line, option in zip(lines, options):  # noqa: B905
        product_id = line.product_id
        others = reading.others.get(product_id, ())
        quantity, milk = _right(reading, product_id, made[product_id])
        marks = {
            "product": product_id not in reading.wanted or product_id in reading.denied,
            "quantity": not quantity,
            "missing": missing,
            "which": bool(others),
            "milk": not milk,
        }
        found.append(
            BasketLine(
                product_id,
                line.quantity,
                tuple(mark for mark in MARKS if marks.get(mark)),
                option.option_id if option else None,
                others,
            )
        )
    return Basket(tuple(found))


# --- The highest price of a wish ------------------------------------------------------------------

# A number as it is written for money, a word or a sign.
_PRICE: Final = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?|[^\W\d_]+|[^\w\s]")
_DOLLARS: Final = frozenset({"$", "dollar", "dollars", "buck", "bucks", "usd"})
_CENTS: Final = frozenset({"cent", "cents", "\u00a2"})
_OTHER_MONEY: Final = frozenset(
    {"\u20ac", "\u00a3", "euro", "euros", "eur", "pound", "pounds", "gbp"}
)
_NOTES: Final = {"fiver": 500, "tenner": 1000}
# What makes a number an amount of money: a limit before or after it.
_LIMIT: Final = frozenset(
    {"under", "below", "within", "than", "most", "over", "above", "exceed", "max", "maximum"}
)
_LIMIT_AFTER: Final = (("max",), ("maximum",), ("tops",), ("or", "less"), ("or", "under"))
_NO_MONEY: Final = frozenset(
    {"people", "persons", "friends", "minutes", "hours", "cups", "shots", "drinks", "%"}
)
# Money that is no price of a wish: more than any, in another currency, or not readable.
_NO_PRICE: Final = 0


def _written(number: str) -> tuple[int, bool]:
    """The cents of a number of dollars in digits, and whether it is written as a price is."""
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", number):
        number = number.replace(",", "")
    whole, _, part = number.replace(",", ".").partition(".")
    if len(whole) > 7 or len(part) > 2:
        return _NO_PRICE, False
    return int(whole) * 100 + int(part.ljust(2, "0")), len(part) == 2


def _price(words: list[str], at: int) -> tuple[int, int, bool] | None:
    """The cents of the number that starts at `at`, read as dollars, where it ends, and whether it
    can only be a price; None when no number starts there. "Three fifty" is 3.50."""
    if words[at] in _NOTES:
        return _NOTES[words[at]], at + 1, True
    if words[at][0].isdecimal():
        cents, sure = _written(words[at])
        return cents, at + 1, sure
    amount = _amount(words, at)
    if amount is None:
        return None
    dollars, end = amount
    part = _amount(words, end) if end < len(words) and not words[end][0].isdecimal() else None
    if words[at] not in _ARTICLES and dollars < 100 and part and 10 <= part[0] < 100:
        return dollars * 100 + part[0], part[1], False
    return dollars * 100, end, False


def _limited(words: list[str], at: int, end: int) -> bool:
    """Whether the number from `at` to `end` is a limit: "under 5", "up to 5", "5 or less"."""
    if words[max(at - 1, 0) : at] and words[at - 1] in _LIMIT:
        return True
    if words[max(at - 2, 0) : at] == ["up", "to"]:
        return True
    return any(tuple(words[end : end + len(each)]) == each for each in _LIMIT_AFTER)


def _money(text: str) -> tuple[frozenset[int], frozenset[int]]:
    """The amounts of money that `text` names, in cents, and its other numbers, each read as
    dollars. A price of a wish must be one of the first, or of the second when there is none."""
    words = _PRICE.findall(re.sub(r"(?<=[^\W\d_])-(?=[^\W\d_])", " ", text.casefold()))
    amounts: list[tuple[int, int, int, bool]] = []  # its start, its end, its cents, is it money
    at = 0
    while at < len(words):
        price = _price(words, at)
        if price is None:
            at += 1
            continue
        cents, end, money = price
        before = words[at - 1] if at else ""
        unit = end + (words[end : end + 1] == ["of"] and words[end + 1 : end + 2] != [])
        after = words[unit] if unit < len(words) else ""
        article = words[at] in _ARTICLES
        if before in _OTHER_MONEY or after in _OTHER_MONEY:
            cents, money = _NO_PRICE, True
        elif after in _CENTS:
            cents, end, money = cents // 100, unit + 1, True
        elif before == "$" or after in _DOLLARS:
            money = True
            if after in _DOLLARS:
                end = unit + 1
                more = end + (words[end : end + 1] == ["and"])  # "5 dollars and 50 cents"
                part = _price(words, more) if more < len(words) else None
                if part and words[more] not in _ARTICLES and 100 <= part[0] < 10_000:
                    said = not _CENTS.isdisjoint(words[part[1] : part[1] + 1])
                    if said or (more == end and part[0] >= 1000):  # "5 dollars 50"
                        cents, end = cents + part[0] // 100, part[1] + said
        elif article or after in _NO_MONEY or words[end : end + 1] == ["of"]:
            at = end
            continue
        elif _limited(words, at, end):
            money = True
        elif words[at:end] == ["one"]:  # "a strong one"
            at = end
            continue
        amounts.append((at, end, cents, money))
        at = end
    sure = {each[2] for each in amounts if each[3]}
    for place in range(1, len(amounts)):
        first, then = amounts[place - 1 : place + 1]
        between = words[first[1] : then[0]]
        if (first[3] or then[3]) and between in (["-"], ["to"], ["or"]):  # "$3-5"
            sure |= {first[2], then[2]}
    return frozenset(sure), frozenset(each[2] for each in amounts)
