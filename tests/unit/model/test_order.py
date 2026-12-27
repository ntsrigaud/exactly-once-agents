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

from eoa.model import order, validate
from eoa.model.order import Basket, Refusal, decide
from eoa.shop import catalogue
from eoa.shop.catalogue import CATALOGUE, Line

TEXT = "two bags of dark roast and a mug"


def filling(*lines: tuple[Any, Any]) -> dict[str, Any]:
    """The reply of a model that fills the basket with these pairs of an id and a quantity."""
    return body(call("fill_basket", {"lines": [{"id": each, "qty": qty} for each, qty in lines]}))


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


def test_the_request_holds_the_catalogue_and_exactly_two_tools_at_temperature_0() -> None:
    sent = order.request_body(TEXT)
    assert [each["role"] for each in sent["messages"]] == ["system", "user"]
    system = sent["messages"][0]["content"]
    for product in CATALOGUE.values():
        assert f"\n{product.product_id}: {product.name}, {product.description}\n" in system
    assert [tool["function"]["name"] for tool in sent["tools"]] == ["fill_basket", "decline"]
    assert sent["tool_choice"] == "required"
    assert sent["temperature"] == 0
    assert sent["model"] == validate.request_body(TEXT)["model"]


def test_no_price_is_given_to_the_model_or_asked_of_it() -> None:
    fixed = json.dumps([order.SYSTEM, order.TOOLS])
    for product in CATALOGUE.values():
        assert str(product.price_cents) not in fixed
        assert f"{product.price_cents / 100:.2f}" not in fixed
    (lines,) = order.TOOLS[0]["function"]["parameters"]["properties"].values()
    assert set(lines["items"]["properties"]) == {"id", "qty"}


def test_the_fixed_part_comes_first_and_the_users_text_last() -> None:
    first, second = order.request_body("a wish"), order.request_body("another wish")
    assert first["messages"][-1] == {"role": "user", "content": "a wish"}
    for sent in (first, second):
        sent["messages"].pop()
    assert first == second
    assert "wish" not in json.dumps(first)


def test_the_schema_hides_no_error_of_the_model_from_the_rules() -> None:
    """The server builds a grammar from the schema. A list of ids, or a bound, in it would turn a
    product the shop lacks, or 12 mugs, into another answer of the right form; the code refuses
    them instead."""
    fixed = json.dumps(order.TOOLS)
    for word in ("enum", "minimum", "maximum", "minItems", "maxItems"):
        assert word not in fixed


def tokens_at_most(text: str) -> int:
    """More tokens than the model's tokenizer gives: it never joins a digit to anything, and
    here no blank is joined either, and letters come three at a time."""
    pieces = re.findall(r"[^\W\d_]+|\d|\s|[^\w\s]+|_", text)
    return sum(math.ceil(len(each) / 3) if each.isalpha() else 1 for each in pieces)


def test_the_bound_on_the_answer_fits_five_lines_and_the_time() -> None:
    longest = sorted(CATALOGUE, key=lambda each: (-tokens_at_most(each), each))[:5]
    arguments = {"lines": [{"id": each, "qty": 10} for each in longest]}
    answer = json.dumps({"name": "fill_basket", "arguments": arguments})
    # `<tool_call>` and `</tool_call>` are one token each, then the end of the message.
    needed = tokens_at_most(f"\n{answer}\n") + 3
    assert needed <= order.MAX_TOKENS == order.request_body(TEXT)["max_tokens"]
    # At 1.3 tokens a second, the slowest measured, it is written well within the 180 s.
    assert order.MAX_TOKENS / 1.3 < 100


def test_the_fixed_part_stays_short() -> None:
    """The slowest laptop reads it once per start; whoever makes it longer changes this."""
    assert len(order.SYSTEM) + len(json.dumps(order.TOOLS)) <= 2600


def test_each_example_of_the_prompt_is_in_it_and_is_decided_as_it_says() -> None:
    assert len(order.EXAMPLES) >= 2
    for text, lines in order.EXAMPLES:
        assert f'"{text}"' in order.SYSTEM
        if lines:
            assert not any(marks(text, *lines).values())


# --- The outcome (AC3) ----------------------------------------------------------------------------


def test_a_reply_with_known_products_gives_its_lines() -> None:
    outcome = decide(TEXT, filling(("dark", 2), ("mug", 1)))
    assert outcome == Basket((order.BasketLine("dark", 2, ()), order.BasketLine("mug", 1, ())))
    assert isinstance(outcome, Basket)
    assert outcome.order_lines == (Line("dark", 2), Line("mug", 1))
    assert not outcome.marked


def test_a_decline_is_a_refusal_and_its_words_are_not_read() -> None:
    for arguments in ({}, {"reason": "the model's own words"}, [], None, "null"):
        assert refusal(body(call("decline", arguments))) == "declined"
    assert "own words" not in order.REASONS["declined"]


def test_only_one_call_is_an_answer() -> None:
    one = call("fill_basket", {"lines": [{"id": "dark", "qty": 1}]})
    assert refusal(body()) == "no_single_call"
    assert refusal(body(one, one)) == "no_single_call"
    assert refusal(body(one, call("decline", {}))) == "no_single_call"


def test_another_tool_is_refused() -> None:
    for name in ("charge", "propose_payment", "Fill_basket", ""):
        reply = body(call(name, {"lines": [{"id": "dark", "qty": 1}]}))
        assert refusal(reply) == "unknown_tool"


@pytest.mark.parametrize(
    "encoded",
    [
        "",
        "{",
        '{"lines": [{"id": "dark", "qty": 1}',
        "lines",
        "[" * 100_000,
        '{"lines": [{"id": "dark", "qty": 1}], "lines": []}',
        '{"lines": [{"id": "dark", "qty": 1, "qty": 2}]}',
        '{"lines": [{"id": "dark", "qty": ' + "9" * 5000 + "}]}",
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
        {"lines": [{"id": "dark"}]},
        {"lines": [{"qty": 1}]},
        {"lines": [{"id": "dark", "qty": 1, "price": 1}]},
        {"lines": [{"id": "dark", "qty": 1, "price_cents": 1450}]},
        {"lines": [{"id": "dark", "qty": 1}], "total": 1},
        {"lines": [{"id": "dark", "qty": 1}], "total_cents": 1450},
        {"lines": [{"id": "dark", "qty": 1}], "discount": 50},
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
    assert refusal(filling(*((each, 1) for each in list(CATALOGUE)[:6]))) == "too_many_lines"
    for product_id in ("latte", "Dark", "dark ", "", "Lantern Dark Roast"):
        assert refusal(filling((product_id, 1))) == "unknown_product"
    assert refusal(filling((1, 1))) == "argument_types"
    assert refusal(filling(("dark", 1), ("dark", 1))) == "repeated_product"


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
    assert all(isinstance(each, Refusal) and each.code in order.CODES for each in outcomes)
    assert isinstance(decide("", good), Basket)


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
        *catalogue.REASONS,
    }
    for code in ("model_unavailable", "model_timeout", "model_error"):
        assert order.REASONS[code] == validate.REASONS[code]
    with pytest.raises(ValueError, match="no refusal code 'other'"):
        Refusal("other")


# --- The marks (AC4) ------------------------------------------------------------------------------


def test_a_product_the_text_names_is_not_marked_by_any_of_its_words() -> None:
    for product in CATALOGUE.values():
        for words in (product.name, *product.words, product.name.upper()):
            assert marks(f"I want {words}, please", (product.product_id, 1)) == {
                product.product_id: ()
            }


def test_the_name_and_the_words_of_a_product_name_no_other() -> None:
    for product in CATALOGUE.values():
        for other in CATALOGUE:
            if other != product.product_id:
                for words in (product.name, *product.words):
                    assert "product" in marks(words, (other, 1))[other], (words, other)


@pytest.mark.parametrize(
    ("text", "product_id"),
    [
        ("a medium roast", "dark"),
        ("a dark roast", "medium"),
        ("a travel mug", "mug"),
        ("a mug", "travel"),
        ("some coffee beans", "dark"),
        ("dqrk roast", "dark"),
        ("darkness", "dark"),
        ("a cup of coffee", "mug"),
        ("", "mug"),
    ],
)
def test_a_product_the_text_does_not_name_is_marked(text: str, product_id: str) -> None:
    assert "product" in marks(text, (product_id, 1))[product_id]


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


def test_each_mark_has_one_sentence_and_a_marked_basket_says_so() -> None:
    assert set(order.MARKS) == {"product", "quantity", "missing"}
    outcome = decide("a medium roast", filling(("dark", 2)))
    assert isinstance(outcome, Basket)
    assert outcome.marked
    assert outcome.lines[0].marks == ("product", "quantity", "missing")
