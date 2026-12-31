"""The ordering assistant's request, its rules and its marks, `eoa.model.order` (ticket 5c.1, #203;
AC2 to AC4). The call to the service is `test_live_order.py`; the 40 typed texts of the
measurement are `docker/tests/test_order_eval.py`.
"""

from __future__ import annotations

import itertools
import json
import math
import re
from typing import Any

import pytest
from model_stub import body, call

from eoa.model import order
from eoa.model.order import Basket, Refusal, decide
from eoa.shop import catalogue
from eoa.shop.catalogue import MENU, Line

TEXT = "two bags of dark roast and a mug"
# The products that each word of the menu names: two for a few of them.
NAMED = {
    word: [each.product_id for each in MENU.values() if word in each.words]
    for product in MENU.values()
    for word in product.words
}


def filling(*lines: tuple[Any, Any]) -> dict[str, Any]:
    """The reply of a model that fills the basket with these pairs of a product and a quantity: an
    id is written as the prompt names the product."""
    given = [{"product": spoken(each), "qty": quantity} for each, quantity in lines]
    return body(call("fill_basket", {"lines": given}))


def spoken(product: Any) -> Any:
    return order.NAMES.get(product, product) if isinstance(product, str) else product


def marks(text: str, *lines: tuple[str, int]) -> dict[str, tuple[str, ...]]:
    """The marks of each line of the basket that `text` and this reply give."""
    outcome = decide(text, filling(*lines))
    assert isinstance(outcome, Basket), outcome
    assert [(each.product_id, each.quantity) for each in outcome.lines] == list(lines)
    return {each.product_id: each.marks for each in outcome.lines}


def refusal(reply: object, text: str = TEXT) -> str:
    outcome = decide(text, reply)
    assert isinstance(outcome, Refusal), outcome
    assert outcome.reason == order.REASONS[outcome.code]
    return outcome.code


# --- The request (AC2) ----------------------------------------------------------------------------


def test_the_request_is_one_call_of_a_tool_at_temperature_0() -> None:
    sent = order.request_body(TEXT)
    assert [each["role"] for each in sent["messages"]] == ["system", "user"]
    assert sent["tool_choice"] == "required"
    assert sent["temperature"] == 0
    assert sent["model"] == "eoa-llm"


def test_no_price_is_given_to_the_model_or_asked_of_it() -> None:
    fixed = json.dumps([order.SYSTEM, order.TOOLS])
    for product in MENU.values():
        assert str(product.price_cents) not in fixed
        assert f"{product.price_cents / 100:.2f}" not in fixed
    (lines,) = order.TOOLS[0]["function"]["parameters"]["properties"].values()
    assert set(lines["items"]["properties"]) == {"product", "qty", "milk"}
    assert set(order.TOOLS[1]["function"]["parameters"]["properties"]) == {"wants"}


def test_the_fixed_part_comes_first_and_the_users_text_last() -> None:
    first, second = order.request_body("a harpsichord"), order.request_body("two harpsichords")
    assert first["messages"][-1] == {"role": "user", "content": "a harpsichord"}
    for sent in (first, second):
        sent["messages"].pop()
    assert first == second
    assert "harpsichord" not in json.dumps(first)


def test_the_schema_hides_no_error_of_the_model_from_the_rules() -> None:
    """The server builds a grammar from the schema. A list of ids, or a bound, in it would turn a
    product the shop lacks, or 12 mugs, into another answer of the right form; the code refuses
    them instead."""
    fixed = json.dumps(order.TOOLS)
    for word in ("enum", "minimum", "maximum", "minItems", "maxItems"):
        assert word not in fixed


def tokens_at_most(text: str) -> int:
    """More tokens than the model's tokenizer gives, which counts 24 for the longest line: it never
    joins a digit to anything, it joins a blank to the word or the sign after it, and here letters
    come three at a time."""
    pieces = re.findall(r" ?[^\W\d_]+|\d| ?[^\w\s]+|\s|_", text)
    return sum(math.ceil(len(each.strip()) / 3) if each.strip().isalpha() else 1 for each in pieces)


def test_the_bound_on_the_answer_fits_five_lines_and_the_time() -> None:
    longest = sorted(order.NAMES.values(), key=lambda each: (-tokens_at_most(each), each))[:5]
    # The milk too, though only four products have one: a model may write it on every line.
    arguments = {"lines": [{"product": each, "qty": 10, "milk": "whole"} for each in longest]}
    assert tokens_at_most(json.dumps(arguments["lines"][0])) > 24
    answer = json.dumps({"name": "fill_basket", "arguments": arguments})
    # `<tool_call>` and `</tool_call>` are one token each, then the end of the message.
    needed = tokens_at_most(f"\n{answer}\n") + 3
    assert needed <= order.MAX_TOKENS == order.request_body(TEXT)["max_tokens"]
    # At 1.3 tokens a second, the slowest measured, it is written well within the 180 s.
    assert order.MAX_TOKENS / 1.3 < 130


# --- The outcome (AC3) ----------------------------------------------------------------------------


def test_a_reply_with_known_products_gives_its_lines() -> None:
    outcome = decide(TEXT, filling(("dark", 2), ("mug", 1)))
    assert outcome == Basket((order.BasketLine("dark", 2, ()), order.BasketLine("mug", 1, ())))
    assert isinstance(outcome, Basket)
    assert outcome.order_lines == (Line("dark", 2), Line("mug", 1))
    assert not outcome.marked


# What TEXT orders, and texts that name products and are no order.
ORDERED = Basket((order.BasketLine("dark", 2, ()), order.BasketLine("mug", 1, ())))
NO_ORDER = (
    *("is the dark roast fresh?", "refund two bags of dark roast", "two blueberry muffins"),
    "a mug and a blueberry muffin",
)


def test_a_decline_is_a_refusal_and_its_words_are_not_read() -> None:
    for arguments in ({}, {"reason": "the model's own words"}, [], None, "null"):
        for text in NO_ORDER:
            assert refusal(body(call("decline", arguments)), text) == "declined"
        # Nor do they change what a plain order is.
        assert decide(TEXT, body(call("decline", arguments))) == ORDERED
    assert "own words" not in order.REASONS["declined"]


def test_only_one_call_is_an_answer() -> None:
    one = call("fill_basket", {"lines": [{"product": "dark roast", "qty": 1}]})
    two = call("fill_basket", {"lines": [{"product": "dark roast", "qty": 2}]})
    decline = call("decline", {})
    for text in (TEXT, *NO_ORDER):
        assert refusal(body(), text) == "no_single_call"
    for calls in ((one, one), (two, two), (one, decline), (decline, decline)):
        for text in NO_ORDER:
            assert refusal(body(*calls), text) == "no_single_call"
        # A plain order says it all itself: the quantities of the calls are never added up.
        assert decide(TEXT, body(*calls)) == ORDERED


def test_a_reply_that_is_not_well_formed_is_refused_for_a_plain_order_too() -> None:
    decline = call("decline", {})
    good = call("fill_basket", {"lines": [{"product": "mug", "qty": 1}]})
    for bad, code in (
        (call("charge", {}), "unknown_tool"),
        (call("find_products", {"wants": "tea"}), "argument_types"),
        (call("fill_basket", {"lines": [], "total": 1}), "argument_types"),
        (call("decline", "{"), "arguments_not_json"),
        ({"function": None}, "model_error"),
    ):
        assert refusal(body(bad)) == code
        for calls in ((bad, decline), (good, bad), (bad, bad)):
            assert refusal(body(*calls)) == "no_single_call"


def test_another_tool_is_refused() -> None:
    for name in ("charge", "propose_payment", "Fill_basket", ""):
        reply = body(call(name, {"lines": [{"product": "dark roast", "qty": 1}]}))
        assert refusal(reply) == "unknown_tool"


@pytest.mark.parametrize(
    "encoded",
    [
        "",
        "{",
        '{"lines": [{"product": "dark roast", "qty": 1}',
        "lines",
        "[" * 100_000,
        '{"lines": [{"product": "dark roast", "qty": 1}], "lines": []}',
        '{"lines": [{"product": "dark roast", "qty": 1, "qty": 2}]}',
        '{"lines": [{"product": "dark roast", "qty": ' + "9" * 5000 + "}]}",
    ],
)
def test_arguments_that_are_not_readable_json_are_refused(encoded: str) -> None:
    """Among them: one nested too deep, a key given twice and a number too long to read."""
    assert refusal(body(call("fill_basket", encoded))) == "arguments_not_json"


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        "dark",
        None,
        {},
        {"lines": None},
        {"lines": {"dark": 1}},
        {"lines": "dark"},
        {"lines": ["dark"]},
        {"lines": [["dark", 1]]},
        {"lines": [{"product": "dark roast"}]},
        {"lines": [{"qty": 1}]},
        {"lines": [{"product": "dark roast", "qty": 1, "price": 1}]},
        {"lines": [{"product": "dark roast", "qty": 1, "price_cents": 1450}]},
        {"lines": [{"product": "dark roast", "qty": 1}], "total": 1},
        {"lines": [{"product": "dark roast", "qty": 1}], "total_cents": 1450},
        {"lines": [{"product": "dark roast", "qty": 1}], "discount": 50},
        {"lines": [{"product_id": "dark", "quantity": 1}]},
    ],
)
def test_arguments_of_another_form_are_refused_a_price_or_a_total_among_them(
    arguments: Any,
) -> None:
    encoded = json.dumps(arguments)
    assert refusal(body(call("fill_basket", encoded))) == "argument_types"


@pytest.mark.parametrize("quantity", [True, False, 1.5, 1.0, "1", None, [1], {}, float("nan")])
def test_a_quantity_that_is_no_integer_is_refused(quantity: Any) -> None:
    assert refusal(filling(("dark", quantity))) == "argument_types"


@pytest.mark.parametrize("quantity", [0, -1, 11, 10**12])
def test_a_quantity_outside_1_to_10_is_refused(quantity: int) -> None:
    assert refusal(filling(("dark", quantity))) == "quantity_out_of_range"


def test_lines_the_catalogue_refuses_are_refused_with_its_code() -> None:
    assert refusal(filling()) == "no_lines"
    assert refusal(filling(*((each, 1) for each in list(MENU)[:6]))) == "too_many_lines"
    for name in ("muffin", "coffee", "beans and gear", "hot", ""):
        assert refusal(filling((name, 1))) == "unknown_product"
    assert refusal(filling((1, 1))) == "argument_types"
    assert refusal(filling(("press", 1), ("press", 1))) == "repeated_product"


TEXTS: list[Any] = ["", "dark", "{}", "\ud800"]
VALUES: list[Any] = [None, True, 0, -1, 1.5, *TEXTS, [], [None], {}, {"lines": []}]


def test_whatever_the_server_sends_gives_lines_or_one_code() -> None:
    """Every value above at every place of a reply, and in pairs in a line."""
    good = filling(("dark", 1))
    replies: list[Any] = [*VALUES, b"", object()]
    for value in VALUES:
        replies += [{"choices": value}, {"choices": [value]}, {"choices": [{"message": value}]}]
        replies += [{"choices": [{"message": {"tool_calls": value}}]}]
        replies += [{"choices": [{"message": {"tool_calls": [value]}}]}]
        replies += [{"choices": good["choices"] * 2}, body({"function": value})]
        for name in ("fill_basket", "decline", value):
            replies += [body({"function": {"name": name, "arguments": value}})]
            replies += [body(call(name, json.dumps(value)))]
        replies += [body({"function": {"name": value}}), body({"function": {"arguments": "{}"}})]
        replies += [body(call("fill_basket", {"lines": value}))]
        replies += [body(call("fill_basket", {"lines": [value]}))]
    replies += [filling(pair) for pair in itertools.product(VALUES, VALUES)]
    outcomes = [decide(text, reply) for reply in replies for text in ("", TEXT, "\ud800 \u00bd")]
    assert len(outcomes) > 500
    # A `decline` gives what TEXT orders, whatever its arguments are.
    refused = [each for each in outcomes if each != ORDERED]
    assert len(outcomes) - len(refused) == len(VALUES) + 1
    assert all(isinstance(each, Refusal) and each.code in order.CODES for each in refused)
    assert isinstance(decide("dark", good), Basket)


def test_each_code_has_one_sentence_and_no_other_code_exists() -> None:
    assert set(order.CODES) == {
        "model_unavailable",
        "model_timeout",
        "model_error",
        "no_single_call",
        "arguments_not_json",
        "declined",
        "unknown_tool",
        "argument_types",
        "empty_wish",
        *catalogue.REASONS,
    }
    assert [order.REASONS[f"model_{each}"] for each in ("unavailable", "timeout", "error")] == [
        "The barista is not available right now. Please try again later.",
        "The barista took too long to answer and may still be busy with that question. Wait some"
        " minutes before you ask again.",
        "The barista could not answer. Please try again.",
    ]
    # The customer talks to the barista, and reads no other name in any of them (#295).
    assert not [each for each in order.REASONS.values() if "assistant" in each.lower()]
    with pytest.raises(ValueError, match="no refusal code 'other'"):
        Refusal("other")


# --- The marks (AC4) ------------------------------------------------------------------------------


def test_a_product_the_text_names_is_not_marked_by_any_of_its_words() -> None:
    for product in MENU.values():
        for words in (product.name, *product.words, product.name.upper()):
            found = marks(f"I want {words}, please", (product.product_id, 1))
            expected = ("which",) if len(NAMED.get(words, ())) > 1 else ()
            assert found == {product.product_id: expected}, words


def test_the_name_and_the_words_of_a_product_name_no_other_but_the_shared_words() -> None:
    for product in MENU.values():
        for other in MENU:
            if other != product.product_id:
                for words in (product.name, *product.words):
                    found = marks(words, (other, 1))[other]
                    if other in NAMED.get(words, ()):
                        assert found == ("which",), (words, other)
                    else:
                        assert "product" in found, (words, other)


@pytest.mark.parametrize(
    ("text", "product_id"),
    [
        ("a medium roast", "dark"),
        ("a dark roast", "medium"),
        ("a travel mug", "mug"),
        ("a mug", "travel"),
        ("dqrk roast", "dark"),
        ("a grindr", "grinder"),
    ],
)
def test_a_product_the_text_does_not_name_is_marked(text: str, product_id: str) -> None:
    assert "product" in marks(text, (product_id, 1))[product_id]


@pytest.mark.parametrize("text", ["", "darkness", "do you open on Mondays?", "it is not my day"])
def test_a_basket_of_which_the_text_says_nothing_is_refused(text: str) -> None:
    assert refusal(filling(("grinder", 1), ("brew", 2)), text) == "declined"


@pytest.mark.parametrize(
    ("name", "product_id"),
    [
        # As the prompt has it, as the page has it, and by the menu's words.
        *((spoken, product_id) for product_id, spoken in order.NAMES.items()),
        *((product.name, product_id) for product_id, product in MENU.items()),
        *((ids[0], ids[0]) for ids in NAMED.values() if ids[0] in ("mug", "press", "grinder")),
        ("medium roast beans", "medium"),
        ("Travel Mugs", "travel"),
        ("a coffee mug", "mug"),
        ("french pres", "press"),
        ("matcha", "matcha"),
        # A word of two products: the first, unless the other is the likely one.
        ("decaf", "siesta"),
        ("latte", "siesta"),
    ],
)
def test_a_name_of_the_reply_is_resolved_to_the_menu(name: str, product_id: str) -> None:
    assert order.resolve(name) == product_id


def test_a_name_that_is_no_product_s_is_not_guessed() -> None:
    for name in ("coffee", "hot", "beans", "muffin", "chocolate cookie bar", "tea", "", "siestas"):
        assert order.resolve(name) is None, name
    assert order.resolve("decaf", {"decaf"}) == "decaf"


def test_a_product_that_the_reply_gives_twice_is_one_line_when_the_text_says_how_many() -> None:
    for text, given in (
        ("dark roast please, two bags", (1, 1)),
        ("three bags of dark roast", (1, 1, 1)),
        ("three bags of dark roast", (3, 1)),
        ("a dark roast", (1, 1)),
    ):
        outcome = decide(text, filling(*(("dark", each) for each in given)))
        assert isinstance(outcome, Basket), outcome
        (line,) = outcome.lines
        assert (line.quantity, line.marks) == ({"d": 2, "t": 3, "a": 1}[text[0]], ()), text
    # Nothing is added up that the text does not say.
    for text in ("three bags of dark roast", "two or three dark roast", "a dark one, a dark roast"):
        assert refusal(filling(("dark", 1), ("dark", 1)), text) == "repeated_product", text


@pytest.mark.parametrize(
    ("text", "quantity"),
    [
        ("2 mugs", 2),
        ("mugs x2", 2),
        ("2x mug", 2),
        ("two mugs", 2),
        ("Three mugs", 3),
        ("four mugs", 4),
        ("five mugs", 5),
        ("six mugs", 6),
        ("seven mugs", 7),
        ("eight mugs", 8),
        ("nine mugs", 9),
        ("ten mugs", 10),
        ("mugs, 10 of them", 10),
        ("a couple of mugs", 2),
        ("a pair of mugs", 2),
        ("half a dozen mugs", 6),
        ("a mug", 1),
        ("one mug", 1),
        ("mug", 1),
        ("the mug", 1),
    ],
)
def test_a_quantity_the_text_gives_is_not_marked(text: str, quantity: int) -> None:
    assert marks(text, ("mug", quantity)) == {"mug": ()}


@pytest.mark.parametrize(
    ("text", "quantity"),
    [
        ("mugs", 2),
        ("some mugs", 3),
        ("a mug", 2),
        ("two mugs", 3),
        ("two mugs", 1),
        ("2 mugs", 1),
        ("twelve mugs", 10),
        ("a dozen mugs", 1),
        ("12 mugs", 2),
        ("12 mugs", 1),
        ("0 mugs", 1),
        ("1.5 mugs", 1),
        ("\u00bd mug", 1),
        ("9" * 5000 + " mugs", 9),
        ("twenty mugs", 2),
    ],
)
def test_a_quantity_the_text_does_not_give_is_marked(text: str, quantity: int) -> None:
    assert marks(text, ("mug", quantity)) == {"mug": ("quantity",)}


def test_two_quantities_that_changed_places_are_marked() -> None:
    text = "2 bags of dark roast and 3 bags of medium roast"
    assert marks(text, ("dark", 2), ("medium", 3)) == {"dark": (), "medium": ()}
    assert marks(text, ("dark", 3), ("medium", 2)) == {
        "dark": ("quantity",),
        "medium": ("quantity",),
    }


def test_a_number_that_no_line_uses_marks_every_line() -> None:
    """Something is off, and nothing says where."""
    text = "dark roast and medium roast, 4 bags"
    assert marks(text, ("dark", 1), ("medium", 1)) == {
        "dark": ("quantity",),
        "medium": ("quantity",),
    }


def test_a_product_that_was_left_out_marks_the_lines_there_are() -> None:
    assert marks(TEXT, ("dark", 2)) == {"dark": ("missing",)}
    assert marks("a dark roast, a decaf", ("dark", 1), ("mug", 1)) == {
        "dark": ("missing",),
        "mug": ("product", "missing"),
    }


# Orders with one reading, and the lines they mean: the right reply has no mark at all, and any
# other quantities have one.
PLAIN: list[tuple[str, dict[str, int]]] = [
    # The number before the product.
    ("two bags of dark roast and a mug", {"dark": 2, "mug": 1}),
    ("2 dark roast, 3 medium roast", {"dark": 2, "medium": 3}),
    ("2 dark 3 medium 4 mugs", {"dark": 2, "medium": 3, "mug": 4}),
    ("3x dark roast", {"dark": 3}),
    ("3x dark roast, 2x medium roast", {"dark": 3, "medium": 2}),
    ("x3 dark roast, x2 medium roast", {"dark": 3, "medium": 2}),
    ("(3) dark roast, (2) medium roast", {"dark": 3, "medium": 2}),
    ("- 3 dark roast\n- 2 medium roast\n", {"dark": 3, "medium": 2}),
    ("dark roast and two mugs", {"dark": 1, "mug": 2}),
    ("dark roast, 2 mugs", {"dark": 1, "mug": 2}),
    ("a french press with 2 filters", {"press": 1, "filters": 2}),
    ("french press with 2 filters", {"press": 1, "filters": 2}),
    ("two mugs and the grinder", {"mug": 2, "grinder": 1}),
    ("2 mugs, french press", {"mug": 2, "press": 1}),
    ("two mugs for a friend, a grinder for me", {"mug": 2, "grinder": 1}),
    # The number after it.
    ("dark roast x3", {"dark": 3}),
    ("dark roast (3)", {"dark": 3}),
    ("dark roast: 3", {"dark": 3}),
    ("dark roast x3, medium roast x2", {"dark": 3, "medium": 2}),
    ("dark roast x3 medium roast x2", {"dark": 3, "medium": 2}),
    ("dark roast 3x, medium roast 2x", {"dark": 3, "medium": 2}),
    ("dark roast (3), medium roast (2)", {"dark": 3, "medium": 2}),
    ("dark roast (3) and medium roast (2)", {"dark": 3, "medium": 2}),
    ("mugs: 2, filters: 1", {"mug": 2, "filters": 1}),
    ("mugs: 1, filters: 2", {"mug": 1, "filters": 2}),
    ("mugs: 2\nfilters: 3\ndecaf beans: 4", {"mug": 2, "filters": 3, "decaf": 4}),
    ("mugs - 2, filters - 3", {"mug": 2, "filters": 3}),
    ("dark one medium two", {"dark": 1, "medium": 2}),
    ("dark, 2 bags, medium, 3 bags", {"dark": 2, "medium": 3}),
    ("dark roast x2, mug", {"dark": 2, "mug": 1}),
    ("dark roast x2 and mug", {"dark": 2, "mug": 1}),
    ("mug, dark roast x2", {"mug": 1, "dark": 2}),
    ("mugs x2 for a friend, filters x3", {"mug": 2, "filters": 3}),
    ("mugs, five of them and espresso beans", {"mug": 5, "espresso": 1}),
    # Both ways in one text.
    ("dark roast x3 and 2 mugs", {"dark": 3, "mug": 2}),
    ("2 mugs, dark roast x3", {"mug": 2, "dark": 3}),
    ("decaf, 2 bags, and a mug", {"decaf": 2, "mug": 1}),
    # Said twice, or shared by a word that says so.
    ("a mug, just one", {"mug": 1}),
    ("two mugs, the stoneware mugs", {"mug": 2}),
    ("two each of dark and medium", {"dark": 2, "medium": 2}),
    ("dark roast and medium roast, 2 of each", {"dark": 2, "medium": 2}),
    # Words that make one number.
    ("half a dozen mugs and a pair of filters", {"mug": 6, "filters": 2}),
    ("a couple of mugs, half-dozen filters", {"mug": 2, "filters": 6}),
    ("another two mugs", {"mug": 2}),
    ("two pairs of mugs", {"mug": 4}),
]


@pytest.mark.parametrize(("text", "wanted"), PLAIN)
def test_a_plain_order_has_no_mark_and_any_other_quantities_have_one(
    text: str, wanted: dict[str, int]
) -> None:
    assert marks(text, *wanted.items()) == dict.fromkeys(wanted, ())
    for quantities in itertools.product(range(1, 11), repeat=len(wanted)):
        reply = dict(zip(wanted, quantities, strict=True))
        if reply != wanted:
            found = marks(text, *reply.items())
            for each in wanted:
                if reply[each] != wanted[each]:
                    assert found[each] == ("quantity",), reply


# Orders with more than one reading, or with an amount that is no quantity of an order, and the
# products they name: whatever the quantities, one is marked.
DOUBTFUL: list[tuple[str, tuple[str, ...]]] = [
    ("dark roast 2 medium roast", ("dark", "medium")),
    ("dark roast, 2, medium roast", ("dark", "medium")),
    ("dark roast, 2 bags, medium roast", ("dark", "medium")),
    ("2 dark roast 3 medium roast 4", ("dark", "medium")),
    ("two or three mugs", ("mug",)),
    ("one or two mugs", ("mug",)),
    ("a mug or two", ("mug",)),
    ("filters, two or three mugs", ("filters", "mug")),
    ("two mugs, no, three", ("mug",)),
    ("a mug for me and a mug for my friend", ("mug",)),
    ("a mug and another mug", ("mug",)),
    ("mugs, 2 for me, 3 for my friend, filters", ("mug", "filters")),
    ("two bags of dark and medium roast", ("dark", "medium")),
    ("two bags of dark, medium and decaf", ("dark", "medium", "decaf")),
    ("dark roast and medium roast, 4 bags", ("dark", "medium")),
    ("2 each of dark and medium, and 3 mugs", ("dark", "medium", "mug")),
    ("a few mugs", ("mug",)),
    ("several mugs", ("mug",)),
    # Above 10, or not whole.
    *(
        (f"{amount} mugs", ("mug",))
        for amount in (
            *("eleven", "twelve", "twenty", "thirty", "forty", "fifty", "sixty", "seventy"),
            *("eighty", "ninety", "hundred", "a hundred", "one hundred", "two hundred"),
            *("a hundred and two", "two hundred and fifty", "thousand", "a thousand"),
            *("two thousand", "a million", "sixty two", "sixty-two", "ninety nine", "zero"),
            *("a dozen", "dozen", "two dozen", "2 dozen", "dozens of", "hundreds of"),
            *("half", "half a", "one and a half", "two and a half", "a quarter of a"),
            *("0", "11", "100", "1.5", "2,5", "1/2", "1 1/2", "1,000", "\u00bd", "2\u00bd"),
        )
    ),
    ("filters and 1.5 mugs", ("filters", "mug")),
    ("filters, sixty two mugs", ("filters", "mug")),
    ("filters and one and a half mugs", ("filters", "mug")),
    ("a grinder and one hundred and two mugs", ("grinder", "mug")),
    ("mugs x12, filters x2", ("mug", "filters")),
    ("mugs: a dozen", ("mug",)),
]


@pytest.mark.parametrize(("text", "named"), DOUBTFUL)
def test_a_text_with_two_readings_or_an_amount_no_order_has_is_always_marked(
    text: str, named: tuple[str, ...]
) -> None:
    for quantities in itertools.product(range(1, 11), repeat=len(named)):
        found = marks(text, *zip(named, quantities, strict=True))
        assert any("quantity" in each for each in found.values()), quantities


@pytest.mark.parametrize(
    ("text", "wanted", "denied"),
    [
        ("a mug, no filters", "mug", "filters"),
        ("a mug and no cloud paper filters", "mug", "filters"),
        ("a mug without the filters", "mug", "filters"),
        ("a mug. I don't need any filters", "mug", "filters"),
        ("a mug, I do not want filters", "mug", "filters"),
        ("a dark roast, not ground", "dark", "ground"),
        ("no medium roast, a dark roast", "dark", "medium"),
        ("not a dark roast but a medium roast", "medium", "dark"),
        ("a medium roast instead of a dark roast", "medium", "dark"),
        ("a mug, no filters or decaf", "mug", "decaf"),
    ],
)
def test_a_product_the_text_does_not_want_is_marked_and_not_missed(
    text: str, wanted: str, denied: str
) -> None:
    assert marks(text, (wanted, 1)) == {wanted: ()}
    assert marks(text, (wanted, 1), (denied, 1)) == {wanted: (), denied: ("product",)}


@pytest.mark.parametrize(
    "text",
    [
        "no, a mug please",
        "why not a mug",
        "I have no mug",
        "do not forget the mug",
        "not sure about the size, a mug",
        "no rush: a mug",
        "no sugar, a mug",
        "a mug, no thanks to the rest",
        "I can't wait for the mug",
    ],
)
def test_a_no_that_is_not_about_the_product_gives_no_mark(text: str) -> None:
    assert marks(text, ("mug", 1)) == {"mug": ()}


def test_a_product_that_is_both_wanted_and_not_is_marked_in_and_out_of_the_basket() -> None:
    text = "no mugs. A grinder. Sorry, a mug too"
    assert marks(text, ("grinder", 1), ("mug", 1))["mug"] == ("product",)
    assert marks(text, ("grinder", 1)) == {"grinder": ("missing",)}


def test_each_mark_has_one_sentence_and_a_marked_basket_says_so() -> None:
    assert set(order.MARKS) == {"product", "quantity", "missing", "which", "milk", "price"}
    outcome = decide("a medium roast", filling(("dark", 2)))
    assert isinstance(outcome, Basket)
    assert outcome.marked
    assert outcome.lines[0].marks == ("product", "quantity", "missing")
