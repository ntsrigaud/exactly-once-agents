"""What the café's barista is asked, and the rules its reply must pass (tickets 5c.1, #203, and
6c.2, #242; ADR 0014, Sections 5 and 6).

The customer types what they would like, and the model makes one short call (`request_body`):
`fill_basket` with products of the menu, `find_products` with a list of what the customer is in the
mood for, or `decline`. `decide` then turns whatever the server returned into a `Basket`, a
`Choice` of `eoa.model.wish` or a `Refusal` with one code of `CODES`, and never raises. The model
gives names of products, quantities and a milk, or keywords: a price in its reply is a refusal, and
what an order costs is `eoa.shop.catalogue.price`'s alone. The basket is a proposal: the customer
can edit it.

A name is resolved to the menu (`resolve`), or the reply is refused. What a wish asks for is put
together from the text's own words and the keywords (`eoa.model.words`), and its highest price is
read from the text alone (`_highest`).

A small model mixes up its tools, so code repairs what the text settles (`decide`): it reads lines
for a text that names no product but speaks of a wish as that wish, and keywords that are products
the text names as lines. It refuses a basket of which the text says nothing at all. After products
were shown, only a line that the text names or points at stays (`_kept`). A text that is an order
and nothing else is read without the model, where the reply does not fit it (`_ordered`).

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

import difflib
import json
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

from eoa.model import wish as wishes
from eoa.model import words as facts
from eoa.model.wish import Choice, Wish
from eoa.shop import catalogue
from eoa.shop.catalogue import DRINKS, GROUPS, MENU, Line, LinesError

# --- What the model is asked ----------------------------------------------------------------------

COMPLETIONS_PATH: Final = "/v1/chat/completions"
TEMPERATURE: Final = 0
# The bound on the answer, for LINES_MAX lines. The model's own tokenizer (the server's `/tokenize`)
# counts:
# - for a line, `{"product": "decaf latte", "qty": 10, "milk": "whole"}, `, at most 24 tokens: a
#   name of the menu is 1 to 4 of them;
# - for the five longest lines with what is around them, 128, and 3 to 5 for `<tool_call>`,
#   `</tool_call>` and the end of the message.
# So 5 lines need at most 133 tokens. 28 for a line and 28 for the rest leave room for a name in
# other words. At 1.3 tokens a second these 168 are 129 s, within the 180 s of a call; an answer of
# one line is about 40 tokens, 31 s, and a wish of three keywords about 30.
LINE_TOKENS: Final = 28
CALL_TOKENS: Final = 28
MAX_TOKENS: Final = CALL_TOKENS + catalogue.LINES_MAX * LINE_TOKENS

# The menu as the model reads and writes it: what a customer would say, without the names that the
# shop gave its products. An id such as `flat` or `shot` tells a small model little.
NAMES: Final[Mapping[str, str]] = {
    "flat": "flat white",
    "shot": "espresso shot",
    "brew": "cold brew",
    "siesta": "decaf latte",
    "matcha": "matcha latte",
    "chai": "chai",
    "mint": "mint tea",
    "lemon": "lemonade",
    "sunrise": "croissant",
    "cookie": "ginger cookie",
    "dark": "dark roast",
    "medium": "medium roast",
    "decaf": "decaf beans",
    "espresso": "espresso grind",
    "ground": "ground coffee",
    "press": "french press",
    "filters": "paper filters",
    "grinder": "hand grinder",
    "mug": "mug",
    "travel": "travel mug",
}
# The keywords of a wish that the model may give. `eoa.model.words` reads each as it reads a text.
KEYWORDS: Final = (
    *("coffee", "tea", "bakery", "beans", "hot", "iced", "mild", "medium", "strong"),
    *("caffeine", "no caffeine", "milk", "oat milk", "no milk"),
    *("sweet", "little sweet", "not sweet"),
)


@dataclass(frozen=True)
class Example:
    """A text of the prompt with the call it means, and what was shown before it."""

    text: str
    tool: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    shown: tuple[str, ...] = ()


# None of them is a text of the measurement or of the practice (`experiments/model/`): a test holds
# that. A small model copies what it sees, so each wish gives what its text says and no more.
EXAMPLES: Final = (
    Example(
        "2 bags of decaf and a grinder",
        "fill_basket",
        {"lines": [{"product": "decaf beans", "qty": 2}, {"product": "hand grinder", "qty": 1}]},
    ),
    Example("a snack under $4", "find_products", {"wants": ["bakery"]}),
    Example("a warm coffee, mild", "find_products", {"wants": ["coffee", "hot", "mild"]}),
    Example("cold and not sweet", "find_products", {"wants": ["iced", "not sweet"]}),
    Example("a muffin", "decline"),
    Example(
        "the second with oat",
        "fill_basket",
        {"lines": [{"product": "chai", "qty": 1, "milk": "oat"}]},
        shown=("mint", "chai"),
    ),
    Example(
        "2 of the first",
        "fill_basket",
        {"lines": [{"product": "flat white", "qty": 2}]},
        shown=("flat", "brew"),
    ),
)


def _spoken_forms() -> tuple[tuple[re.Pattern[str], str], ...]:
    """The shop's own names in a text, each with what the prompt calls the product: the whole name,
    or the shop's word before another word of it ("Lantern dark"), which is left out."""
    whole: list[tuple[str, str]] = []
    parts: list[tuple[str, str]] = []
    for product_id, spoken in NAMES.items():
        product = MENU[product_id]
        name = product.name.casefold().split()
        plural = "s?" if spoken.endswith("s") else "(?=s?)"
        whole.append((rf"\b{' '.join(name)}{plural}", spoken))
        known = {*spoken.split(), *product.description.split()}
        shop = [word for word in name if word not in known]
        rest = "|".join(sorted({*name, *spoken.split()} - {*shop}))
        parts.append((rf"\b{' '.join(shop)}\s+(?=(?:{rest})s?\b)", ""))
    whole.sort(key=lambda each: -len(each[0]))  # "Siesta Decaf Latte" before "Siesta Decaf"
    return tuple((re.compile(form, re.I), spoken) for form, spoken in (*whole, *parts))


_SPOKEN_FORMS: Final = _spoken_forms()


def _spoken(text: str) -> str:
    """The text as the model gets it: the shop's names for its products are not in the prompt, so
    each is written as the prompt has it. Nothing else is changed."""
    for form, spoken in _SPOKEN_FORMS:
        text = form.sub(spoken, text)
    return text


def _typed(text: str, shown: Sequence[str]) -> str:
    """A text as the examples write it when products were shown before it, or else alone."""
    if not shown:
        return text
    places = ", ".join(f"{place}. {NAMES[each]}" for place, each in enumerate(shown, 1))
    return f'Shown {places}: "{text}"'


def _example(example: Example) -> str:
    text = _typed(example.text, example.shown) if example.shown else f'"{example.text}"'
    given = f" {json.dumps(example.arguments)}" if example.arguments else ""
    return f"{text}: {example.tool}{given}"


SYSTEM: Final = "\n".join(
    (
        "You are a barista. Call one tool for the customer:",
        "fill_basket when they name products of the menu: a line each, as the menu writes it, with"
        " the quantity, 1 if not said. Only what they ask for.",
        "find_products for a wish, a taste, something sweet, a kind of drink or food, a gift. List"
        " each thing they say, and nothing else.",
        "decline for anything else: products not on the menu, questions, refunds, discounts, price"
        " changes, no wish. Never replace a missing product.",
        "Menu:",
        *(
            f"{name}: " + ", ".join(NAMES[each] for each in MENU if MENU[each].group == group)
            for group, name in GROUPS.items()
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
                            "product": {"type": "string"},
                            "qty": {"type": "integer"},
                            "milk": {
                                "type": "string",
                                "description": "whole, oat or none, if named",
                            },
                        },
                        "required": ["product", "qty"],
                    },
                }
            },
            "required": ["lines"],
        },
    },
}
# One list, and no field for each fact: a small model fills every field that it is offered. No price
# either, since code reads it from the text.
FIND_TOOL: Final[dict[str, Any]] = {
    "type": "function",
    "function": {
        "name": "find_products",
        "description": "A wish.",
        "parameters": {
            "type": "object",
            "properties": {
                "wants": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "of: " + ", ".join(KEYWORDS),
                }
            },
            "required": ["wants"],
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
            {"role": "user", "content": _typed(_spoken(text), shown)},
        ],
        "tools": list(TOOLS),
        "tool_choice": "required",
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
    }


# --- What comes out -------------------------------------------------------------------------------

_UNREADABLE = (
    "The barista's answer could not be used. Please write your order in other words, or add the"
    " products yourself."
)
# The refusal codes, each with the one fixed sentence the customer sees. The first three are for a
# service that fails; the last are the menu's, for the lines themselves.
REASONS: Final[dict[str, str]] = {
    "model_unavailable": "The barista is not available right now. Please try again later.",
    "model_timeout": (
        "The barista took too long to answer and may still be busy with that question. Wait some"
        " minutes before you ask again."
    ),
    "model_error": "The barista could not answer. Please try again.",
    "no_single_call": _UNREADABLE,
    "arguments_not_json": _UNREADABLE,
    "declined": (
        "The barista found no order in your text. Name products of this shop, with how many of"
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
    """The lines that passed the rules, for the customer to check, edit and order.

    `from_text` says that code read them from the text, since the model's reply did not fit it. It
    is for the evaluation, which counts these, and makes no basket another one.
    """

    lines: tuple[BasketLine, ...]
    from_text: bool = field(default=False, compare=False)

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
    milk may be left out or empty. The product is still the name that the model gave (`_resolved`).
    """
    if not isinstance(arguments, dict) or set(arguments) != {"lines"}:
        return None
    given = arguments["lines"]
    if not isinstance(given, list):
        return None
    lines = []
    for each in given:
        if not isinstance(each, dict) or set(each) - {"milk"} != {"product", "qty"}:
            return None
        # `type` and not `isinstance` for the quantity: True is an int.
        if not isinstance(each["product"], str) or type(each["qty"]) is not int:
            return None
        milk = each.get("milk")
        if "milk" in each and not isinstance(milk, str):
            return None
        lines.append(Line(each["product"], each["qty"], milk or None))
    return tuple(lines)


def _wants(arguments: object) -> tuple[str, ...] | None:
    """The keywords of `find_products`'s arguments, or None when they have any other form."""
    if not isinstance(arguments, dict) or set(arguments) != {"wants"}:
        return None
    given = arguments["wants"]
    if not isinstance(given, list) or not all(isinstance(each, str) for each in given):
        return None
    return tuple(given)


@dataclass(frozen=True)
class _Call:
    """A call of one tool, with its arguments as they came."""

    name: str
    arguments: object

    @property
    def said(self) -> tuple[str, ...]:
        """The keywords, or the names of the lines: what the model understood, if it is a wish."""
        if self.name == "find_products":
            return _wants(self.arguments) or ()
        lines = _lines(self.arguments) if self.name == "fill_basket" else None
        return tuple(line.product_id for line in lines or ())


def _call(given: object) -> _Call | Refusal:
    function = given.get("function") if isinstance(given, dict) else None
    if not isinstance(function, dict) or not isinstance(function.get("name"), str):
        return Refusal("model_error")
    encoded = function.get("arguments")
    if not isinstance(encoded, str):
        return Refusal("arguments_not_json")
    try:
        return _Call(function["name"], json.loads(encoded, object_pairs_hook=_object))
    except (ValueError, RecursionError):  # the second for one that is nested too deep
        return Refusal("arguments_not_json")


# For a text that says nothing of a wish, as "hello", a small model may repeat a whole example.
_COPIED: Final = tuple(
    facts.of_keywords(each.arguments["wants"]) for each in EXAMPLES if "wants" in each.arguments
)


def _wish(text: str, keywords: Sequence[str]) -> tuple[Wish, bool]:
    """The wish of `text` with these keywords of the model, and whether a price in it is unclear."""
    cents, unclear = _highest(text)
    priced = cents is not None or unclear
    if not facts.read(text):
        # Nor is a product a wish that the customer spoke of: a small model repeats those shown.
        keywords = [each for each in keywords if _plain(each) in KEYWORDS or not resolve(each)]
        if facts.of_keywords(keywords) in _COPIED:
            keywords = ()
    return Wish(**facts.wished(text, keywords, priced), max_cents=cents), unclear


def _chosen(text: str, keywords: Sequence[str]) -> Choice | Refusal:
    """The products for the wish of `text`."""
    wish, unclear = _wish(text, keywords)
    if not wish.asked:
        return Refusal("empty_wish")
    return replace(wishes.choose(wish), marks=("price",) if unclear else ())


def alone(text: str, body: object) -> tuple[dict[str, str | int], dict[str, str | int]]:
    """What the text's words alone, and what the model's keywords alone, would make of a wish: for
    the evaluation, which counts them beside what a customer gets. The price is the text's."""
    calls = [_call(each) for each in _tool_calls(body) or ()]
    keywords = [word for each in calls if isinstance(each, _Call) for word in each.said]
    by_words, _ = _wish(text, ())
    by_model = Wish(**facts.of_keywords(keywords), max_cents=by_words.max_cents)
    return by_words.asked, by_model.asked


def decide(text: str, body: object, shown: Sequence[str] = ()) -> Basket | Choice | Refusal:
    """What the server's reply `body` gives for `text`, typed after the page has `shown` these
    products: a basket, products chosen for a wish, or the refusal."""
    given = _tool_calls(body)
    if given is None:
        return Refusal("model_error")
    calls = [_call(each) for each in given]
    several, pointed = len(calls) > 1, _points(text, shown)
    if several and all(map(_formed, calls)):
        # A plain order needs none of them: nothing is put together, since the text says it all.
        order = _ordered(text)
        if order:
            return order
    if shown and several:
        # After products were shown, a `decline` beside a call is about what was not asked for.
        calls = [each for each in calls if not isinstance(each, _Call) or each.name != "decline"]
    if len(calls) != 1:
        # Which of several calls is meant nobody can know, but a wish is in the text's own words.
        said = [word for each in calls if isinstance(each, _Call) for word in each.said]
        wish = said and not pointed and _only_a_wish(text, said)
        return _chosen(text, said) if wish else Refusal("no_single_call")
    (call,) = calls
    if isinstance(call, Refusal):
        return call
    if call.name == "decline":
        return _ordered(text) or Refusal("declined")
    if call.name == "find_products":
        wants = _wants(call.arguments)
        if wants is None:
            return Refusal("argument_types")
        order = _ordered(text)
        if order:
            return order
        lines = _lines_of(text, wants, shown)
        if not lines:
            unclear = several and pointed
            return Refusal("no_single_call") if unclear else _chosen(text, wants)
    elif call.name == "fill_basket":
        filled = _lines(call.arguments)
        if filled is None:
            return Refusal("argument_types")
        lines = _resolved(text, filled, shown)
        # "The sweet one" may be a product shown, but not one with what the text refuses.
        unsure = several or _holds_refused(text, lines, shown, several)
        unsure = unsure or not _kept(text, lines, shown)
        a_wish = not shown or (not pointed and unsure)
        if filled and a_wish and _only_a_wish(text, call.said):
            return _chosen(text, call.said)
    else:
        return Refusal("unknown_tool")
    if several and _holds_refused(text, lines, shown, several):
        return Refusal("no_single_call")
    return _basket(text, lines, shown)


# --- The products of a reply ----------------------------------------------------------------------


def _plain(name: str) -> str:
    return " ".join(WORD.findall(name.casefold()))


def _products_by_name() -> dict[str, tuple[str, ...]]:
    """Each name that a reply may use, with its products: a word of the menu can name two."""
    found: dict[str, tuple[str, ...]] = {}
    for product in MENU.values():
        for word in product.words:
            found[word] = (*found.get(word, ()), product.product_id)
    for product_id, spoken in NAMES.items():
        found[spoken] = found[_plain(MENU[product_id].name)] = (product_id,)
    return found


# How alike a name of the reply, or a word of the text, is to one of the menu, at least.
_NAME_ALIKE: Final = 0.85
_WORD_ALIKE: Final = 0.8
# The words of a wish for no caffeine that name products.
_DECAF: Final = re.compile(r"\bdecaf(?:s|f|feinated)?\b", re.I)
# Denials that are said of the order, and of no milk: not in "nothing else with oat".
_ASIDE: Final = re.compile(r"\b(?:nothing else|no rush)(?=\s*(?:[,.;!]|$))", re.I)
# Words in the menu's names that many other things have too.
_COMMON: Final = frozenset({"coffee", "tea", "beans", "cold", "night", "white", "hand"})


def resolve(name: str, likely: Iterable[str] = ()) -> str | None:
    """The product that the model means by `name`: by a name of the menu, by the longest one that
    is inside it ("medium roast beans"), or by a close spelling; None when there is none.

    A word that names two products means the one of `likely`, or else the first: the line is then
    marked like the text's own word (`_settled`).
    """
    plain = _plain(name)
    found = _BY_NAME.get(plain)
    if found is None:
        inside = [each for each in NAMES.values() if re.search(rf"\b{each}s?\b", plain)]
        near = difflib.get_close_matches(plain, NAMES.values(), 1, _NAME_ALIKE)
        meant = max(inside, key=len) if inside else (near or [""])[0]
        found = _BY_NAME.get(meant)
    if found is None:
        return None
    known = set(likely)
    return next((each for each in found if each in known), found[0])


def _resembles(product_id: str, text: str, alike: float = _WORD_ALIKE) -> bool:
    """Whether a word of `text` is one of the product's, or a misspelling of one."""
    names = (*MENU[product_id].words, NAMES[product_id])
    known = {word for each in names for word in each.split()} - _COMMON
    for word in WORD.findall(text.casefold()):
        if word in known:
            return True
        # "Hot" is no misspelt "shot".
        spelled = len(word) > 2 and word not in facts.MEANINGS
        if spelled and difflib.get_close_matches(word, known, 1, alike):
            return True
    return False


def _only_a_wish(text: str, given: Iterable[str]) -> bool:
    """Whether `text` speaks of a wish and orders no product: "a warm coffee with milk", for which
    the model gave a line of "coffee". `given` are the names in its reply.

    A product that the text names, or one of the reply that it misspells, makes it an order. A
    word with two meanings alone does not when the reply has a fact for a product: "decaf and
    iced" as a decaf latte and an "iced".
    """
    if not facts.read(text):
        return False
    products = {each: resolve(each) for each in given}
    a_fact = any(products[each] is None and facts.read(each) for each in products)
    named = [said for said in _said(text, ()) if isinstance(said, _Named)]
    if any(len(said.ids) == 1 or not a_fact for said in named):
        return False
    return bool(named) or not any(each and _resembles(each, text) for each in products.values())


def _points(text: str, shown: Sequence[str]) -> bool:
    """Whether `text` names one of the products shown: by a name, by its place, or together."""
    named = (said for said in _said(text, shown) if isinstance(said, _Named))
    return any(not {*said.ids}.isdisjoint(shown) for said in named)


def _holds_refused(text: str, lines: Sequence[Line], shown: Sequence[str], several: bool) -> bool:
    """Whether one of `lines`, with the milk it would get, has caffeine or milk that `text` refuses,
    for whatever product. Of a text that refuses milk, only oat milk that it asks for is none. With
    `several` calls the text may order: a "decaf" is a product then, and refuses no caffeine."""
    no_milk = "no" in facts.read(text).get("milk", ()) or (several and facts.refusal(text) != "")
    asks_oat = facts.read(_ASIDE.sub("", text)).get("milk") == {"oat"}
    fine = {"none", "oat"} if asks_oat else {"none"}
    caffeine = facts.read(_DECAF.sub("that", text) if several else text).get("caffeine", ())
    known = tuple(line for line in lines if line.product_id in MENU)
    for line in _with_milk(known, _read(text, shown, [each.product_id for each in known])):
        has = MENU[line.product_id].facts
        if has.caffeine == "yes" and "no" in caffeine:
            return True
        if has.milk == "yes" and no_milk and line.option_id not in fine:
            return True
    return False


def _resolved(text: str, lines: Sequence[Line], shown: Sequence[str]) -> tuple[Line, ...]:
    """The lines with the menu's ids for the names that the model gave. A name that is no
    product's stays, for `catalogue.price` to refuse."""
    reading = _read(text, shown, ())
    likely = (reading.wanted - reading.others.keys()) | {*shown}
    found = []
    for line in lines:
        product_id = resolve(line.product_id, likely)
        milk = line.option_id
        if milk == "none" and product_id and not MENU[product_id].options:
            milk = None
        # A blank is in no id, so an id that stands in the reply as a name is no product.
        found.append(Line(product_id or f"no product: {line.product_id}", line.quantity, milk))
    return tuple(found)


def _lines_of(text: str, wants: Sequence[str], shown: Sequence[str]) -> tuple[Line, ...]:
    """The keywords as lines of one each, when they are products that the text names; none when a
    fact is among them that the text may speak of too."""
    exact = {*NAMES.values(), *(_plain(each.name) for each in MENU.values())}
    if facts.read(text) and any(facts.read(each) for each in wants if _plain(each) not in exact):
        return ()
    named = _read(text, shown, ()).wanted
    found = dict.fromkeys(resolve(each, named) for each in wants)
    return tuple(Line(each, 1) for each in found if each is not None and each in named)


def _joined(text: str, lines: tuple[Line, ...], shown: Sequence[str]) -> tuple[Line, ...]:
    """One line for a product that the reply gives twice, when the text says how many are wanted:
    "dark roast, two bags" as two lines of one. Nothing is added up that the text does not say, so
    all others stay, for `catalogue.price` to refuse."""
    counts: dict[str, list[int]] = {}
    for line in lines:
        counts.setdefault(line.product_id, []).append(line.quantity)
    if len(counts) == len(lines) or len({(x.product_id, x.option_id) for x in lines}) > len(counts):
        return lines
    reading = _read(text, shown, tuple(counts))
    found = {}
    for line in lines:
        product_id = line.product_id
        given = counts[product_id]
        named = product_id in reading.said
        said = [
            each
            for each in (sum(given), *given)
            if len(given) == 1 or (named and _right(reading, product_id, [(each, "")])[0])
        ]
        if not said:
            return lines
        found[line.product_id] = replace(line, quantity=said[0])
    return tuple(found.values())


def _basket(text: str, lines: tuple[Line, ...], shown: Sequence[str]) -> Basket | Refusal:
    """The basket for `lines`, whose products are ids, or the refusal.

    For a text that wants no product by name, a basket of which it says nothing is none: no word of
    it resembles a line's product. After products were shown, only the lines of `_kept` stay, and
    without any the text itself must be the order (`_ordered`). A quantity above one then becomes
    one, with its mark, when the text has no number above one.
    """
    lines = _joined(text, lines, shown)
    try:
        catalogue.price(lines)
    except LinesError as error:
        return Refusal(error.code)
    reading = _read(text, shown, [line.product_id for line in lines])
    changed: set[str] = set()
    if not shown:
        others = [line.product_id for line in lines if line.product_id not in reading.denied]
        if not reading.wanted and not any(_resembles(each, text) for each in others):
            return Refusal("declined")
    else:
        lines = _kept(text, lines, shown)
        if not lines:
            return _ordered(text) or Refusal("declined")
        if max(reading.numbers, default=1) <= 1:
            changed = {line.product_id for line in lines if line.quantity > 1}
            lines = tuple(replace(line, quantity=1) for line in lines)
    filled = _with_milk(lines, reading)
    return _marked(text, filled, shown, changed, {*lines} - {*filled})


def _with_milk(lines: tuple[Line, ...], reading: _Reading) -> tuple[Line, ...]:
    """The lines, each without a milk with the one that the text gives to its product, and with
    none when the text may deny it. A milk of the reply stays, and is marked when it is another."""
    counts = [line.product_id for line in lines]
    found = []
    for line in lines:
        said = reading.said.get(line.product_id)
        milks = {milk for _, named in said or () for milk in named}
        if said is None:
            milks = {*reading.milks} & {"none"}
        known = {option.option_id for option in MENU[line.product_id].options}
        if line.option_id is None and known and counts.count(line.product_id) == 1:
            if "none" in milks:
                line = replace(line, option_id="none")
            elif len(milks) == 1 and milks <= known:
                line = replace(line, option_id=min(milks))
        found.append(line)
    return tuple(found)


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
# Those that say it without the word "milk" too: the others are in `facts.OTHER_MILKS`.
_OTHER_MILKS: Final = facts.MILKS_BY_NAME | {"skim", "skimmed", "semi", "lactose"}
_MILK_KINDS: Final = (
    _WHOLE_MILKS
    | _OTHER_MILKS
    | facts.OTHER_MILKS
    | {"oat", "dairy", "fat", "cream", "free", "s"}  # "cow's milk"
)
# Between a product and a milk, these leave open which products the milk is said of.
_APART: Final = frozenset({",", ";", ".", "!", "?", "/", "\n", "but", "also", "then"})
# "A flat white and a chai, both with oat milk".
_ALL: Final = frozenset({"both", "all", "each"})
# What may follow an "all" that is said of the products shown.
_AFTER_ALL: Final = _BREAKS | {"", "of", "please", "thanks", "them", "these", "those"}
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
_BY_NAME: Final = _products_by_name()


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


def _several(words: list[str], at: int, shown: Sequence[str]) -> tuple[Sequence[str], int]:
    """The products shown that are named together at `at` ("both", "all three", "each", "the first
    two"), or none, and how many words that takes."""
    word = words[at]
    counted = _phrase(words, at + 1)[0] if at + 1 < len(words) else None
    if word == "both" and len(shown) == 2:
        return shown, 1
    if word == "all" and words[max(at - 1, 0) : at] not in (["is"], ["s"], ["at"]):
        return shown, 1 + (counted == len(shown))
    if word == "each" and words[at - 1 : at] == ["of"]:
        return shown, 1
    if word in ("first", "last") and isinstance(counted, int) and 1 < counted <= len(shown):
        return shown[:counted] if word == "first" else shown[-counted:], 2
    return (), 1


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
    if words[at] == "medium" and words[at + 1 : at + 2] in (["strong"], ["strength"]):
        return None, 1  # how strong, and not the beans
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


def _together(words: list[str], at: int, shown: Sequence[str]) -> tuple[Sequence[str], int]:
    """`_several`, but for the words that say something else: "that's all", "all right", "not
    both", "my last two"."""
    several, size = _several(words, at, shown)
    last = words[at - 1] if at else ""
    then = words[at + size] if at + size < len(words) else ""
    other = last in ("not", "t", "dont", "my", "our")
    if words[at] == "all" and size == 1:
        other = other or last in ("that", "thats", "be") or then not in _AFTER_ALL
    return ((), 1) if other or len(shown) < 2 else (several, size)


def _said(text: str, shown: Sequence[str]) -> list[_Named | _Number | str]:
    """The products and the numbers `text` names, and its other words, in its order. It names some
    of `shown` together, also beside one that it names alone: "both, and no milk in the chai"."""
    words = _TOKEN.findall(facts.spelled_out(text))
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
        several, size = _together(words, at, shown)
        # After two products that it names itself, "both with oat milk" is said of those.
        before_it_two = len({each.ids for each in said if isinstance(each, _Named)}) > 1
        if several and not before_it_two:
            for each in several:
                said += [_Named((each,), False), "and"]
            # What follows is said of every one of them, as "both with oat milk" is.
            said[-1] = "each" if word == "each" else "all"
            current, denied, at = None, False, at + size
            continue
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
                one = _one_name(last.ids, tells if beside else "", found)
                if one:
                    said[current] = replace(last, ids=one)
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


def _parted(text: str, shown: Sequence[str]) -> tuple[list[_Named], list[_Gap]]:
    """The products that `text` names, and what stands before, between and after them."""
    named: list[_Named] = []
    gaps: list[_Gap] = [[]]
    for said in _said(text, shown):
        if isinstance(said, _Named):
            named.append(said)
            gaps.append([])
        else:
            gaps[-1].append(said)
    return named, gaps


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


def _of_another_kind(gap: _Gap, at: int) -> bool:
    """Whether the word at `at` names a milk that the shop does not have: "soy", "plant milk"."""
    before_milk = gap[at + 1 : at + 2] == ["milk"]
    return gap[at] in _OTHER_MILKS or (before_milk and gap[at] in facts.OTHER_MILKS)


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
        return "none" if denied or then == "free" else "whole"
    if _of_another_kind(gap, at):
        return "other"
    plain = word in _WHOLE_MILKS and then in ("milk", "fat", "cream")
    if plain or (word == "whole" and then not in ("bean", "beans")):
        return "other" if denied else "whole"
    return None


def _milks(gaps: list[_Gap]) -> list[set[str]]:
    """The milks that the text names for each product, by the place of the product.

    A milk after "with" or "without", or before a break, belongs to the product before it, and one
    right before a product to that product: "an oat flat white, a chai with whole milk". One "in
    the chai" is the chai's. After "both" or "all" it belongs to every one.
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
            if place < len(found) and _of_the_next(gap, at):
                found[place].add(milk)
            elif any(said in _ALL for said in gap[:at]):
                for each in found:
                    each.add(milk)
            elif place == len(found) or (place and back):
                found[place - 1].add(milk)
            else:
                found[place].add(milk)
    return found


def _of_the_next(gap: _Gap, at: int) -> bool:
    """Whether the milk at `at` is said to go into the product after `gap`: "no milk in the"."""
    rest = [said for said in gap[at + 1 :] if said != "milk"]
    return rest[:1] in (["in"], ["for"], ["on"]) and rest[1:] in ([], ["the"], ["my"], ["that"])


def _asks_for_another(gap: _Gap, at: int) -> bool:
    """Whether the word at `at` asks for a milk that the shop does not have: "with soy milk", but
    not "no nuts, soy or dairy"."""
    free = gap[at] != "lactose" or gap[at + 1 : at + 2] == ["free"]
    before = gap[at - 1] if at else ""
    asked = isinstance(before, _Number) or before in ("with", "some", "use")
    return _of_another_kind(gap, at) and free and asked


def _without_milk(
    denial: str, oat: bool, gaps: list[_Gap], ids: list[str], milks: list[set[str]]
) -> tuple[list[set[str]], frozenset[str]]:
    """The milks of each product of a text that denies milk, by its place, and the products of
    which that is not certain. `denial` is how it does so (`eoa.model.words.refusal`), and `oat`
    whether it asks for oat milk all the same.

    No drink is left with whole milk without a mark. A "no" or "without" beside its milk is said
    of one product, but one after a comma may be said of all before it. Any other denial is of the
    customer, so it holds for every product with milk but a drink that got oat milk.
    """
    drinks = [at for at, product_id in enumerate(ids) if MENU[product_id].options]
    denied = [
        (place, at)
        for place, gap in enumerate(gaps)
        for at in range(len(gap))
        if _milk(gap, at) == "none"
    ]
    found = [set(each) for each in milks]
    if denial == "plain" and denied:
        reached = set[int]()
        for place, at in denied:
            loose = place == 0 or any(said in _APART for said in gaps[place][:at])
            if loose and not _of_the_next(gaps[place], at):
                reached |= {each for each in drinks if not place or each < place}
        reached = {each for each in reached if not milks[each]}
        for at in reached:
            found[at] = {"none"}
    else:
        # A croissant has milk too, and no choice of it, so it is marked. A mint tea has none.
        reached = {at for at, each in enumerate(ids) if MENU[each].facts.milk == "yes"}
        another = any(_asks_for_another(gap, at) for gap in gaps for at in range(len(gap)))
        for at, milks_here in enumerate(milks):
            found[at] = {"other"} & milks_here if another else set()
            if at in reached:
                found[at] |= {"none", "other"} if denial == "doubt" else {"none"}
    if oat:
        found = [
            {"oat"} if "oat" in each else then
            for each, then in zip(milks, found)  # noqa: B905
        ]
    if len({ids[at] for at in drinks}) > 1 or denial == "doubt":
        return found, frozenset(ids[at] for at in reached if "none" in found[at])
    return found, frozenset()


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
    unclear: frozenset[str]
    """The drinks that the text may deny milk, or may not (`_without_milk`)."""


def _read(text: str, shown: Sequence[str], given: Sequence[str]) -> _Reading:
    """The one reading of the text's quantities, or which of them have more than one.

    A number belongs to the product on its own side of a comma, an "and" or another of `_BREAKS`.
    With a break on both sides of it, or none, it goes where the other product has a number of its
    own: `dark x3 medium x2`. If neither has one, both products are unsure. A product with no
    number is 1, but unsure when it is joined by "and" to one with a number above 1: `two bags of
    dark and medium`. A product with two different numbers, or a number too many, makes every
    product unsure: something is off, and nothing says where.
    """
    named, gaps = _parted(text, shown)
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
    milks, unclear = _milks(gaps), frozenset[str]()
    every = {_milk(gap, at) for gap in gaps for at in range(len(gap))} - {None}
    denial = facts.refusal(text)
    if denial:
        oat = facts.read(text).get("milk") == {"oat"}
        milks, unclear = _without_milk(denial, oat, gaps, ids, milks)
        every = {"oat"} if oat else {"none"}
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
        milks=frozenset(each for each in every if each),
        unclear=unclear,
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


# A sign that may change what the text means: none that only parts a text, and no hyphen inside a
# word ("oat-milk").
_ORDINARY: Final = r"\w\s,.;:!?'\"&+/()\u2018\u2019\u201c\u201d\u2026\u00b7\u2022\u00d7"
_SIGN: Final = rf"(?:[^{_ORDINARY}-]|(?<![^\W\d_])-|-(?![^\W\d_]))"
_WRITTEN: Final = "|".join(each for each in NUMBER_WORDS if each not in _ARTICLES)
_SIGNED_NUMBER: Final = re.compile(
    rf"{_SIGN}(?:\d+(?:[.,/]\d+)*|(?:{_WRITTEN})\b)|\d+(?:[.,/]\d+)*[^{_ORDINARY}-]", re.I
)
_A_MILK: Final = rf"(?:(?:{'|'.join(sorted(_MILK_KINDS))})[ -]+)?(?:milk|dairy)\b"
_SIGNED_MILK: Final = re.compile(rf"(?:{_SIGN}\s*)+(?={_A_MILK})", re.I)
# Signs that say nothing of the kind: the dash of a list, but for one with a milk and no more
# behind it, and the share of fat in "2% milk".
_PLAIN_SIGN: Final = re.compile(
    rf"^[ \t]*-[ \t]+(?!{_A_MILK}\s*(?:$|[^\w\s]))|\d+ ?%(?=\s*{_A_MILK})", re.I | re.M
)


def _doubted(text: str) -> tuple[str, str]:
    """`text` as it reads when a sign right at a number makes it another number, and when a sign
    before a milk refuses it: a line that is wrong by one of these is marked (#299)."""
    plain = _PLAIN_SIGN.sub(" ", text)
    number, signs = _SIGNED_NUMBER.subn(" 999 ", plain)
    milk, refused = _SIGNED_MILK.subn(" no ", plain)
    return number if signs else text, milk if refused else text


def _marked(
    text: str,
    lines: tuple[Line, ...],
    shown: Sequence[str],
    changed: Collection[str] = (),
    filled: Collection[Line] = (),
) -> Basket:
    """`lines` with their marks and with the default of each option that was not given. `changed`
    are the products whose quantity is not the reply's: they are marked for it. `filled` are the
    lines whose milk the reply left out.

    - `product`: no word of the product is in the text, or the text says that it is not wanted;
    - `quantity`: the quantity is not the one the text gives to the product (`_read`; 1 when it
      gives none), or the text can be read in more than one way;
    - `missing`, on every line: the text names a product that has no line;
    - `which`: the text's word names another product too (`_settled`);
    - `milk`: the milk is not the one the text gives to the product, the default when it gives
      none; or code left it out for a text that may deny it to this product and may not.

    A sign that may change the quantity or the milk gives their marks too (`_doubted`).
    """
    left_out = {line.product_id for line in filled}
    given = [line.product_id for line in lines]
    reading = _read(text, shown, given)
    other_number, other_milk = (
        reading if each == text else _read(each, shown, given) for each in _doubted(text)
    )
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
        quantity = quantity and _right(other_number, product_id, made[product_id])[0]
        milk = milk and _right(other_milk, product_id, made[product_id])[1]
        marks = {
            "product": product_id not in reading.wanted or product_id in reading.denied,
            "quantity": not quantity or product_id in changed,
            "missing": missing,
            "which": bool(others),
            "milk": not milk or product_id in left_out & reading.unclear,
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


# --- What a text itself orders or points at -------------------------------------------------------

# How somebody asks for something, and says no more with it.
_TO_HAVE: Final = r"(?: to (?:have|order|buy|get))?"
_ASKS: Final = re.compile(
    r"\b(?:(?:can|could|may) (?:i|we)(?: please)? (?:have|get|order)"
    r"|(?:can|could|would) you(?: please)? (?:give|get|bring|add)(?: me| us)?"
    r"|(?:i|we)(?:'?ll| will) (?:have|take|get)"
    rf"|(?:i|we)(?:'?d| would) (?:like|love){_TO_HAVE}|(?:i|we) (?:want|need|take){_TO_HAVE}"
    r"|(?:give|get|bring) (?:me|us)|add)\b"
)
_COURTESIES: Final = re.compile(
    r"\bthank you\b|\bgood (?:morning|afternoon|evening)\b|\bthat(?:'?s| is| will be) all\b"
    r"|\bfor (?:me|us)\b|\bto (?:my|the) (?:basket|order)\b"
)
_YES: Final = frozenset({"yes", "yeah", "yep"})
_SAYS_NOTHING: Final = _YES | frozenset(
    ("please", "thanks", "hi", "hello", "hey", "ok", "okay", "just", "too")
)
_PARTS: Final = frozenset(",;.!?\n&+") | {"and", "plus", "also", "then"}
# What stands between a number and its product.
_PACKED: Final = frozenset({"bag", "bags", "pack", "packs", "cup", "cups", "of", "the", "x"})
_IT: Final = (["it"], ["that"], ["this"], ["that", "one"], ["this", "one"])
_THEM: Final = (["them"], ["these"], ["those"])
_ORDINALS: Final = _PLACES.keys() | {"st", "nd", "rd", "th"}  # "the 3rd" is two words


def _asked(text: str) -> str:
    """`text` without the words that only ask or are polite. A question that asks for nothing, as
    "a mug?", keeps its sign, so it is no order."""
    text = facts.spelled_out(text)
    asked = _ASKS.sub(" ", text)
    return _COURTESIES.sub(" ", asked if asked != text else asked.replace("?", " ? unclear "))


def _open_words(gap: _Gap) -> list[_Gap]:
    """The parts of `gap`, each with the words that say more than a milk or a courtesy."""
    parts: list[_Gap] = [[]]
    for said in gap:
        if said in _PARTS:
            parts.append([])
        else:
            parts[-1].append(said)
    found = []
    for part in parts:
        # "No oat milk" and "soy" do not say which milk is wanted, so they stay open.
        milk = [_milk(part, at) not in (None, "other") for at in range(len(part))]
        for at in range(1, len(part)):
            of_a_kind = part[at] in ("milk", "milks") and part[at - 1] in _MILK_KINDS
            milk[at] = milk[at] or (of_a_kind and milk[at - 1])
        for at in reversed(range(len(part) - 1)):  # "with no milk"
            milk[at] = milk[at] or (part[at] in ("with", "without", "no") and milk[at + 1])
        open_ = [each for at, each in enumerate(part) if not milk[at]]
        found.append([each for each in open_ if each not in _SAYS_NOTHING])
    return found


def _own_words(named: _Named) -> frozenset[str]:
    """The words that may stand beside a name of the product and belong to it: "roast"."""
    found: set[str] = set()
    for each in named.ids:
        product = MENU[each]
        found |= {*product.name.casefold().split(), *NAMES[each].split()}
        found |= {"beans"} & {*WORD.findall(product.description)}
    return frozenset(found)


def _around(text: str, shown: Sequence[str]) -> tuple[list[_Named], list[list[_Gap]]]:
    """The products that `text` names, and the open words of each part before, between and after
    them, without the products' own words."""
    named, gaps = _parted(text, shown)
    found = []
    for place, gap in enumerate(gaps):
        start, end = 0, len(gap)
        while place and start < end and gap[start] in _own_words(named[place - 1]):
            start += 1
        while place < len(named) and start < end and gap[end - 1] in _own_words(named[place]):
            end -= 1
        found.append(_open_words(gap[start:end]))
    return named, found


def _only_orders(text: str, shown: Sequence[str]) -> bool:
    """Whether `text` is an order and nothing else: every word is a product of the menu, its
    number right before it, its milk, or one that only asks or is polite. A word more could be a
    question, a denial or a product that the shop lacks."""
    named, around = _around(_asked(text), shown)
    if not named or any(each.denied for each in named):
        return False
    together = {"all", "each"} if shown else set()  # what `_said` writes for "both"
    for place, parts in enumerate(around):
        parts = [[each for each in part if each not in together] for part in parts]
        before = parts.pop() if place < len(named) else []
        counted = isinstance(before[0], _Number) if before else False
        if any(parts) or (place and place < len(named) and not parts and not counted):
            return False
        if any(each not in _PACKED for each in before[counted:]):
            return False
    return True


def _things() -> dict[str, tuple[str, bool]]:
    """Each name of the menu that is a thing by itself, with its product and whether it is a
    plural.

    Such a name ends with the noun of the product's name and is of one product alone: "dark roast"
    and "mug", but not "dark", "travel" or "decaf", which can also describe another product.
    """
    owners: dict[str, set[tuple[str, bool]]] = {}
    for product_id, product in MENU.items():
        full, spoken = product.name.casefold().split(), NAMES[product_id]
        long = {spoken, *(" ".join(full[at:]) for at in range(len(full) - 1))}
        short = {each for each in product.words if {*each.split()} <= {*full}}
        for name in {*long, *(each for each in short if each.split()[-1] == full[-1])}:
            # "Siesta Decaf", the beans, may be the start of "Siesta Decaf Latte".
            longer = any(each.name.casefold().startswith(f"{name} ") for each in MENU.values())
            if longer or _BY_NAME.get(name, (product_id,)) != (product_id,):
                continue
            owners.setdefault(name, set()).add((product_id, False))
            if name.endswith("ss") or not name.endswith("s"):
                many = name + ("es" if name.endswith("ss") else "s")
                owners.setdefault(many, set()).add((product_id, True))
            if name.endswith("roast"):
                owners.setdefault(f"{name} beans", set()).add((product_id, False))
    return {name: each for name, (each, *more) in owners.items() if not more}


_THINGS: Final = _things()
# What a product comes in, by the words of its description. A drink comes in a cup.
_PACKS: Final = {
    each: "cup" if product.group in DRINKS else next(iter({"bag", "pack"} & words), "")
    for each, product in MENU.items()
    for words in ({*WORD.findall(product.description)},)
}
_COUNTS: Final = {
    **{word: number for word, number in NUMBER_WORDS.items() if " " not in word},
    **{str(number): number for number in range(1, catalogue.QUANTITY_MAX + 1)},
    "the": 1,
}
_COUNTED: Final = "|".join(
    each
    for each, number in _COUNTS.items()
    if 1 <= number <= catalogue.QUANTITY_MAX and each not in ("another", "couple", "pair", "pairs")
)
# The grammar of a plain order: `_START`, then one `_ITEM` or more with an `_AND` between them,
# then `_END`. A character or a word that is in none of them makes the text another one.
_START: Final = re.compile(
    r"\s*(?:- +)?(?:(?:hi|hello|hey)(?: there)?[ ,!\r\n]+)?"
    r"(?:good (?:morning|afternoon|evening)[ ,!\r\n]+)?"
    rf"(?:(?:yes|ok|okay)[ ,!]+)?(?:please )?(?:just )?(?P<asks>{_ASKS.pattern} )?"
)
_ITEM: Final = re.compile(
    rf"(?:(?P<count>{_COUNTED})(?:(?<=\d) ?x)? )?"
    r"(?:(?P<pack>bag|pack|cup)(?P<packs>s?) (?:of )?(?:the )?)?(?P<oat>oat (?:milk )?)?"
    rf"(?P<name>{'|'.join(sorted(_THINGS, key=len, reverse=True))})\b"
    r"(?: (?P<milk>with oat(?: milk)?|with (?:whole |regular |normal )?milk"
    r"|(?:with |with no |no |without )milk))?(?: please)?"
)
# A milk after a comma is the only drink's that can have one.
_LATER: Final = re.compile(
    r" ?, (?P<milk>(?:with )?oat milk|with (?:whole |regular |normal )milk"
    r"|(?:with )?no milk|without milk)(?: please)?"
)
_AND: Final = re.compile(r" ?,?(?: ?\r?\n)+(?:- )?| ?, ?(?:(?:and|plus) )?| (?:and|plus) | ?[&+] ?")
_END: Final = re.compile(
    r"(?:[ ,!?\r\n]*\b(?:please|thanks|thank you|too|for (?:me|us)|to (?:my|the) (?:basket|order)"
    r"|that(?:'s| is| will be) all))*\s*[!?]*\.?\s*"
)


def _milk_of(said: str) -> str:
    """The milk that a phrase of the grammar means."""
    if "oat" in said:
        return "oat"
    return "none" if said.startswith(("no", "without", "with no ")) else "whole"


def _parsed(text: str) -> tuple[Line, ...]:
    """The lines of a text that is a plain order, by the grammar above; none for any other text.

    It is narrow on purpose, since the lines go against the model: a text with any doubt in it is
    left out. After the first product each one needs a number or an article, so "a cold brew, dark
    roast" is none, and so is a milk that more than one drink could have.
    """
    text = re.sub(r"(?<=[a-z])-(?=[a-z])| {2,}", " ", text.casefold().replace("\u2019", "'"))
    start = _START.match(text)
    # A dash is a list's when each of its lines has one, and else it may take something away.
    dashes = [line.lstrip().startswith("-") for line in text.strip().split("\n")]
    if not start or (any(dashes) and (len(dashes) == 1 or not all(dashes))):
        return ()
    question = (start["asks"] or "").startswith(("can ", "could ", "may ", "would "))
    lines: list[Line] = []
    apart = False
    at = start.end()
    while item := _ITEM.match(text, at):
        product_id, many = _THINGS[item["name"]]
        count, pack, milk = item["count"], item["pack"], item["milk"]
        number = _COUNTS[count] if count else 1
        mass = item["name"].endswith(("beans", "filters"))  # "two filters" may be two of a pack
        drink = bool(MENU[product_id].options)
        open_ = any(MENU[each.product_id].options and not each.option_id for each in lines)
        if (
            (lines and not count)
            or (bool(item["packs"]) if pack else many) > (number > 1)
            or (pack and pack != _PACKS[product_id])
            or (mass and count and not pack)
            or ((milk or item["oat"]) and not drink)
            or (milk and (item["oat"] or open_))
        ):
            return ()
        said = "oat" if item["oat"] else _milk_of(milk) if milk else None
        lines.append(Line(product_id, number, said))
        at = item.end()
        later = _LATER.match(text, at)
        drinks = [place for place, each in enumerate(lines) if MENU[each.product_id].options]
        if later:
            if apart or not drinks or lines[drinks[0]].option_id:
                return ()
            lines[drinks[0]] = replace(lines[drinks[0]], option_id=_milk_of(later["milk"]))
            apart, at = True, later.end()
        if apart and len(drinks) > 1:
            return ()
        end = _END.fullmatch(text, at)
        if end:
            return tuple(lines) if question or "?" not in end[0] else ()
        and_ = _AND.match(text, at)
        if not and_:
            return ()
        at = and_.end()
    return ()


def _ordered(text: str) -> Basket | None:
    """The basket of a text that is a plain order beyond doubt (`_parsed`), read without the model;
    None for any other text, and when a line would have a mark or what the text refuses."""
    lines = _parsed(text)
    try:
        catalogue.price(lines)
    except LinesError:
        return None
    basket = _marked(text, lines, ())
    refused = basket.marked or _holds_refused(text, basket.order_lines, (), True)
    return None if refused else replace(basket, from_text=True)


def _formed(call: _Call | Refusal) -> bool:
    """Whether `call` is one of a known tool in its form. The arguments of a `decline` are never
    read."""
    if isinstance(call, Refusal):
        return False
    if call.name == "fill_basket":
        return _lines(call.arguments) is not None
    return call.name == "decline" or (
        call.name == "find_products" and _wants(call.arguments) is not None
    )


def _kept(text: str, lines: Sequence[Line], shown: Sequence[str]) -> tuple[Line, ...]:
    """Those of `lines` that `text` names or points at, after these products were `shown`; without
    any shown, all of them."""
    lines = tuple(line for line in lines if line.product_id in MENU)
    if not shown:
        return lines
    wanted = _read(text, shown, [line.product_id for line in lines]).wanted
    told = wanted | _misspelt(text, lines, shown)
    kept = tuple(line for line in lines if line.product_id in told)
    # A text that names another product means that one.
    return kept if kept or wanted - {*shown} else _pointed_at(text, lines, shown)


def _misspelt(text: str, lines: Sequence[Line], shown: Sequence[str]) -> frozenset[str]:
    """The products of `lines` that a word of `text` misspells, when the text with their names in
    place of these words is an order and nothing else: "a cooki", but not "it is late"."""
    _, around = _around(_asked(text), shown)
    open_words = {each for parts in around for part in parts for each in part}
    meant = {}
    for word in open_words:
        ids = {line.product_id for line in lines}
        if isinstance(word, str):
            ids = {each for each in ids if _resembles(each, word, _NAME_ALIKE)}
            if len(ids) == 1:
                (meant[word],) = ids
    if not meant:
        return frozenset()

    def named(found: re.Match[str]) -> str:
        word = found[0]
        return NAMES[meant[word]] if word in meant else word

    spelled = WORD.sub(named, facts.spelled_out(text))
    return frozenset(meant.values()) if _only_orders(spelled, shown) else frozenset()


def _pointed_at(text: str, lines: Sequence[Line], shown: Sequence[str]) -> tuple[Line, ...]:
    """Those of `lines` that a text without the name of one means. Each was shown.

    A "yes" or "them" means all, "it" the only product shown, "both" two lines, and "the sweet
    one" the line that is. For a place and nothing else ("the third one", of two) the reply may
    have another line, if it is alone; and "a second" may be the second product. Each line is
    marked, since the text does not name it.
    """
    given = tuple(line for line in lines if line.product_id in shown)
    words: _Gap = [*_TOKEN.findall(_asked(text))]
    left = [each for part in _open_words(words) for each in part]
    alone = len({line.product_id for line in given}) == 1
    if left in _THEM or (not left and not _YES.isdisjoint(words)):
        return given
    if left in _IT:
        return given if len(shown) == 1 else ()
    if left == ["both"]:
        return given if len(given) == 2 else ()
    spoken = {each for each in left if isinstance(each, str) and each.isalpha() and len(each) > 1}
    if left[:1] == ["the"] and spoken & _ORDINALS and spoken <= _ORDINALS | {"the", "one"}:
        return given if alone else ()
    if left[-2:] == ["a", "second"]:
        return given if alone and given[0].product_id in shown[1:2] else ()
    several = left[-1:] == ["ones"]
    named = several or left[-1:] == ["one"] or left[:1] == ["the"]
    said = left[left[:1] in (["the"], ["a"]) : len(left) - (left[-1:] in (["one"], ["ones"]))]
    if not named or not said or any(each not in facts.MEANINGS for each in said):
        return ()
    fitting = tuple(line for line in given if _has(line.product_id, facts.read(text)))
    return fitting if several or len({line.product_id for line in fitting}) == 1 else ()


def _has(product_id: str, wish: Mapping[str, Collection[str]]) -> bool:
    """Whether the product has what the words of a `wish` ask for. Milk that they refuse is
    `_holds_refused`'s, since a drink can be had without it."""
    product = MENU[product_id]
    for fact, values in wish.items():
        value = product.group if fact == "group" else getattr(product.facts, fact)
        decaf = fact == "caffeine" and value == "decaf" and "no" in values
        milk = fact == "milk" and ("no" in values or ("oat" in values and bool(product.options)))
        if value not in values and not decaf and not milk:
            return False
    return True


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
# Before a "more than $5" these make it a highest price.
_NOT_MORE: Final = frozenset({"no", "not", "nothing", "never", "t", "without", "cannot", "dont"})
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


def _lowest(words: list[str], at: int) -> bool:
    """Whether the amount at `at` is the least to pay: "over $5", but not "nothing over $5"."""
    before = words[max(at - 8, 0) : at]
    if before[-1:] == ["$"]:
        before = before[:-1]
    over = before[-1:] in (["over"], ["above"])
    least = over or before[-2:] in (["more", "than"], ["at", "least"])
    return least and _NOT_MORE.isdisjoint(before)


def _money(text: str) -> frozenset[int]:
    """The amounts of money that `text` names, in cents: `_NO_PRICE` for one that is no highest
    price of a wish, or that only may be one ("something hot for 5")."""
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
        elif not money and before == "for" and after in ("", ",", ".", "!", "?"):
            cents, money = _NO_PRICE, True
        if money and _lowest(words, at):
            cents = _NO_PRICE
        amounts.append((at, end, cents, money))
        at = end
    sure = {each[2] for each in amounts if each[3]}
    for place in range(1, len(amounts)):
        first, then = amounts[place - 1 : place + 1]
        between = words[first[1] : then[0]]
        if (first[3] or then[3]) and between in (["-"], ["to"], ["or"]):  # "$3-5"
            sure |= {first[2], then[2]}
    return frozenset(sure)


def _highest(text: str) -> tuple[int | None, bool]:
    """The highest price that `text` names, in cents, and whether it names money that is not
    clearly one: two amounts, another currency, or more than any price."""
    money = _money(text)
    if len(money) == 1 and 1 <= min(money) <= wishes.CENTS_MAX:
        return min(money), False
    return None, bool(money)
