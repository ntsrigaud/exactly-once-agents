"""What the café's barista is asked and what code makes of its reply (ticket 6c.2, #242; ADR 0014,
Sections 5 and 6): a wish and its price, a follow-up, a word with two meanings, and the milk.

The rules and marks of a plain order are `test_order.py`; the choice of products is `test_wish.py`.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import pytest
from model_stub import body, call

from eoa.model import order, wish
from eoa.model.order import Basket, Refusal, decide
from eoa.model.wish import Choice, Wish
from eoa.shop.catalogue import MENU, MILKS, Line

ADR = Path(__file__).resolve().parents[3] / "docs" / "adr" / "0014-the-cafe.md"


def filling(*lines: tuple[Any, ...]) -> dict[str, Any]:
    """The reply of a model that fills the basket: an id, a quantity and perhaps a milk."""
    keys = ("id", "qty", "milk")
    return body(
        call("fill_basket", {"lines": [dict(zip(keys, line, strict=False)) for line in lines]})
    )


def finding(**fields: Any) -> dict[str, Any]:
    return body(call("find_products", fields))


def basket(text: str, *lines: tuple[Any, ...], shown: tuple[str, ...] = ()) -> Basket:
    outcome = decide(text, filling(*lines), shown)
    assert isinstance(outcome, Basket), outcome
    return outcome


def marks(text: str, *lines: tuple[Any, ...], shown: tuple[str, ...] = ()) -> list[Any]:
    return [each.marks for each in basket(text, *lines, shown=shown).lines]


def choice(text: str, **fields: Any) -> Choice:
    outcome = decide(text, finding(**fields))
    assert isinstance(outcome, Choice), outcome
    return outcome


def code(outcome: object) -> str:
    assert isinstance(outcome, Refusal), outcome
    return outcome.code


# --- The request ----------------------------------------------------------------------------------


def test_the_prompt_holds_every_product_of_the_menu_and_three_tools() -> None:
    sent = order.request_body("a wish")
    system = sent["messages"][0]["content"]
    for product in MENU.values():
        assert f"\n{product.product_id}: {product.name}" in system
    assert [tool["function"]["name"] for tool in sent["tools"]] == [
        "fill_basket",
        "find_products",
        "decline",
    ]


def test_the_model_is_asked_for_the_fields_of_a_wish_and_requires_none() -> None:
    asked = order.FIND_TOOL["function"]["parameters"]
    assert "required" not in asked
    assert list(asked["properties"]) == [*wish.VALUES, "max_price"]
    told = dict(re.findall(r"(\w+): ([^;]+)", order.FIND_TOOL["function"]["description"]))
    assert {field: tuple(each.split(", ")) for field, each in told.items()} == dict(wish.VALUES)
    (lines,) = order.FILL_TOOL["function"]["parameters"]["properties"].values()
    assert lines["items"]["required"] == ["id", "qty"]
    told = re.findall(r"\w+", lines["items"]["properties"]["milk"]["description"])
    assert {each.option_id for each in MILKS} <= set(told)


def test_a_follow_up_says_what_was_shown_in_the_last_message_alone() -> None:
    plain = order.request_body("the second one")
    follow_up = order.request_body("the second one", ("flat", "siesta"))
    assert plain["messages"].pop()["content"] == "the second one"
    assert follow_up["messages"].pop() == {
        "role": "user",
        "content": "The customer was just shown: 1. flat, 2. siesta.\n"
        "The customer typed: the second one",
    }
    assert plain == follow_up


# What the server's template (Qwen2.5, with tools) puts around the fixed part.
TEMPLATE = (
    "<|im_start|>system\n",
    "\n\n# Tools\n\nYou may call one or more functions to assist with the user query.\n\nYou are"
    " provided with function signatures within <tools></tools> XML tags:\n<tools>",
    "\n</tools>\n\nFor each function call, return a json object with function name and arguments"
    " within <tool_call></tool_call> XML tags:\n<tool_call>\n"
    '{"name": <function-name>, "arguments": <args-json-object>}\n</tool_call><|im_end|>\n',
    "<|im_start|>user\n<|im_end|>\n<|im_start|>assistant\n",
)


# The words of the products' names and ids that no other text has often, so they are split.
RARE = {
    word
    for each in MENU.values()
    for word in (each.product_id, *each.name.casefold().split())
    if word not in ("coffee", "tea", "medium", "paper", "white", "garden", "night")
}


def tokens_about(text: str) -> int:
    """About how many tokens Qwen2.5's tokenizer gives, on the safe side: it is not at hand here.

    It splits a text as this pattern does: a word with the one blank or sign before it, each digit
    alone, a run of signs, line ends; the marks of its template are one token each. A run of signs
    is counted as one. A common word is one token however long it is, but here it is one for each
    seven letters begun, and a word of a product's name one for each four.

    Checked by hand against the one count the server gave for such a prompt: the payment prompt of
    commit 907c7cf has 467 tokens, and this gives 474.
    """
    text = re.sub(r"<\|im_(?:start|end)\|>|</?tool_call>", "\0", text)
    pieces = re.findall(r"[^\r\n\w]?[^\W\d_]+|\d| ?(?:[^\s\w]|_)+[\r\n]*|\s*[\r\n]+|\s+", text)
    words = [re.sub(r"[\W\d_]", "", each).casefold() for each in pieces]
    return sum(max(1, math.ceil(len(each) / (4 if each in RARE else 7))) for each in words)


def test_the_estimate_counts_a_text_as_the_pattern_of_the_tokenizer_splits_it() -> None:
    # `two`, ` mugs`, `,`, ` `, `1`, `0`, ` "`, `cold`, `"`, ` lemonade` for two, and the line end.
    assert tokens_about('two mugs, 10 "cold" lemonade\n') == 12


def test_the_fixed_part_is_at_most_800_tokens() -> None:
    tools = "".join("\n" + json.dumps(tool) for tool in order.TOOLS)
    start, before, after, end = TEMPLATE
    assert tokens_about(start + order.SYSTEM + before + tools + after + end) <= 800


def test_a_wish_with_every_field_fits_the_bound_on_the_answer() -> None:
    longest = {field: max(values, key=len) for field, values in wish.VALUES.items()}
    answer = {"name": "find_products", "arguments": {**longest, "max_price": 10000.99}}
    assert tokens_about(f"<tool_call>\n{json.dumps(answer)}\n</tool_call>") < order.MAX_TOKENS


def test_each_example_of_the_prompt_is_decided_as_it_says() -> None:
    told = order.SYSTEM
    for example in order.EXAMPLES:
        assert f'"{example.text}"' in told
        outcome = decide(example.text, body(call(example.tool, example.arguments)), example.shown)
        if example.tool == "decline":
            assert code(outcome) == "declined"
        elif example.tool == "find_products":
            assert isinstance(outcome, Choice)
            assert (outcome.marks, outcome.left_out) == ((), None)
            assert outcome.products
        else:
            assert isinstance(outcome, Basket)
            assert not outcome.marked, outcome
    # One for each call and a follow-up, and none that fills every field.
    assert {each.tool for each in order.EXAMPLES} == {"fill_basket", "find_products", "decline"}
    assert any(each.shown for each in order.EXAMPLES)
    for each in order.EXAMPLES:
        assert each.tool != "find_products" or len(each.arguments) <= 3


# --- A wish ---------------------------------------------------------------------------------------


def test_a_wish_becomes_products_of_the_menu() -> None:
    found = choice(
        "something warm, not too strong, under $5", served="hot", strength="mild", max_price=5
    )
    assert found == wish.choose(Wish(served="hot", strength="mild", max_cents=500))
    assert [each.product.product_id for each in found.products] == ["flat", "siesta", "mint"]


@pytest.mark.parametrize(
    "fields",
    [
        {"served": "warm"},
        {"product": "flat"},
        {"products": ["flat"], "served": "hot"},
        {"reason": "it is lovely"},
        {"max_cents": 500},
        {"max_price": "5"},
        {"max_price": -1},
        {"lines": [{"id": "flat", "qty": 1}]},
    ],
)
def test_a_wish_of_another_form_is_refused(fields: Any) -> None:
    assert code(decide("something warm under $5", finding(**fields))) == "argument_types"


# Numbers as JSON can write them: each is one that no wish and no line can have.
ODD_NUMBERS = (
    *("1e308", "-1e308", "1.7976931348623157e308", "1e999", "-1e999", "1e-320"),
    *("NaN", "Infinity", "-Infinity", "0.0", "-0.0", "true", "false", "null"),
)
ODD_INTEGERS = ("0", "-1", "1" + "0" * 400, "-1" + "0" * 400)
# More digits than Python reads as an integer.
TOO_LONG = "1" + "0" * 5000


def test_no_number_of_the_model_raises() -> None:
    for number in (*ODD_NUMBERS, *ODD_INTEGERS):
        for wished in (f'{{"max_price": {number}}}', f'{{"served": "hot", "max_price": {number}}}'):
            outcome = decide("something warm under $5", body(call("find_products", wished)))
            assert code(outcome) == "argument_types", number[:30]
        line = f'{{"lines": [{{"id": "mug", "qty": {number}}}]}}'
        expected = "quantity_out_of_range" if number in ODD_INTEGERS else "argument_types"
        assert code(decide("a mug", body(call("fill_basket", line)))) == expected, number[:30]
    for name, given in (
        ("find_products", f'{{"max_price": {TOO_LONG}}}'),
        ("fill_basket", f'{{"lines": [{{"id": "mug", "qty": {TOO_LONG}}}]}}'),
    ):
        assert code(decide("a mug", body(call(name, given)))) == "arguments_not_json"


@pytest.mark.parametrize("number", ["9" * 480, "1" + ",000" * 120, "0", "-5", "1e308", "0.001"])
def test_no_number_of_the_text_raises(number: str) -> None:
    found = choice(f"something warm under ${number}", served="hot", max_price=7)
    assert (found.wish, found.marks) == (Wish(served="hot"), ("price",))
    assert "quantity" in marks(f"{number} mugs", ("mug", 7))[0]
    assert "product" in marks(f"the {number}th", ("flat", 1), shown=("flat", "mint"))[0]


@pytest.mark.parametrize(
    ("text", "price"),
    [
        ("something under $5", 5),
        ("something under 5", 5),
        ("something under 5$", 5),
        ("something for 5 dollars", 5),
        ("at most five bucks", 5),
        ("a fiver at most", 5),
        ("up to 4.50", 4.5),
        ("up to 4,50 dollars", 4.5),
        ("less than four fifty", 4.5),
        ("under four ninety nine", 4.99),
        ("under 5 dollars and 50 cents", 5.5),
        ("no more than 350 cents", 3.5),
        ("a dollar", 1),
        ("a couple of dollars", 2),
        ("between $3 and $5", 5),
        ("3 to 5 dollars", 3),
        ("something hot for 5", 5),
        ("something for twenty-five dollars", 25),
        ("under $1,000", 1000),
        ("$5 or less", 5),
        ("5 max", 5),
        ("I have $5.", 5),
    ],
)
def test_a_price_that_stands_in_the_text_is_a_limit(text: str, price: float) -> None:
    found = choice(text, served="hot", max_price=price)
    assert (found.wish.max_cents, found.marks) == (round(price * 100), ())


@pytest.mark.parametrize(
    ("text", "price"),
    [
        ("something cheap", 5),
        ("something warm", 4),
        ("a strong one", 1),
        ("something under $5", 4),
        ("something under $5", 50),
        ("under $5 for 2 people", 2),
        ("under four fifty", 4),
        ("under 45 cents", 45),
        ("under 5 euros", 5),
        ("\u20ac5 at most", 5),
        ("", 5),
    ],
)
def test_a_price_that_does_not_stand_in_the_text_is_not_applied_and_marked(
    text: str, price: float
) -> None:
    found = choice(text, served="hot", max_price=price)
    assert (found.wish, found.marks) == (Wish(served="hot"), ("price",))


@pytest.mark.parametrize("text", ["warm, under $5", "warm, at most 5", "warm for five dollars"])
def test_money_in_the_text_that_the_call_lacks_is_marked(text: str) -> None:
    assert choice(text, served="hot").marks == ("price",)


@pytest.mark.parametrize("text", ["something warm", "a warm one for 2 people", "2 warm drinks"])
def test_a_wish_without_money_has_no_mark(text: str) -> None:
    assert choice(text, served="hot").marks == ()


def test_a_wish_with_nothing_left_is_refused() -> None:
    assert code(decide("something nice", finding())) == "empty_wish"
    every = dict.fromkeys((*wish.VALUES, "max_price"), "any")
    assert code(decide("something nice", finding(**every))) == "empty_wish"
    assert code(decide("something cheap", finding(max_price=5))) == "empty_wish"
    assert code(decide("under $4", finding(max_price=5))) == "empty_wish"
    assert "Two codes are new" in ADR.read_text(encoding="utf-8")
    assert f'`empty_wish`: "{order.REASONS["empty_wish"]}"' in ADR.read_text(encoding="utf-8")


def test_no_reply_shows_a_product_that_is_not_on_the_menu() -> None:
    for product_id in ("latte", "muffin", "Flat", ""):
        assert code(decide("a muffin", filling((product_id, 1)))) == "unknown_product"


# --- The milk of a line ---------------------------------------------------------------------------


def test_a_line_has_the_milk_that_was_given_or_the_default_of_its_product() -> None:
    found = basket("a flat white and a cookie", ("flat", 1), ("cookie", 1, "none"))
    assert found.order_lines == (Line("flat", 1, "whole"), Line("cookie", 1))
    found = basket("a chai with oat milk", ("chai", 1, "oat"))
    assert found.order_lines == (Line("chai", 1, "oat"),)


def test_a_milk_the_product_does_not_have_is_refused() -> None:
    for line in (("cookie", 1, "oat"), ("shot", 1, "whole"), ("flat", 1, "soy"), ("flat", 1, "")):
        assert code(decide("one", filling(line))) == "unknown_option"
    for milk in (None, 1, True, ["oat"]):
        assert code(decide("one", filling(("flat", 1, milk)))) == "argument_types"
    twice = filling(("flat", 1), ("flat", 2, "whole"))
    assert code(decide("flat whites", twice)) == "repeated_product"


@pytest.mark.parametrize(
    ("text", "lines"),
    [
        ("a flat white", [("flat", 1)]),
        ("a flat white with oat milk", [("flat", 1, "oat")]),
        ("an oat flat white", [("flat", 1, "oat")]),
        ("oat milk flat white please", [("flat", 1, "oat")]),
        ("a flat white, oat milk please", [("flat", 1, "oat")]),
        ("a flat white with whole milk", [("flat", 1)]),
        ("a flat white with regular milk", [("flat", 1, "whole")]),
        ("a flat white with milk", [("flat", 1)]),
        ("a chai without milk", [("chai", 1, "none")]),
        ("a chai, no milk", [("chai", 1, "none")]),
        ("a chai, I don't want any milk", [("chai", 1, "none")]),
        ("two chais with oat milk and a cookie", [("chai", 2, "oat"), ("cookie", 1)]),
        ("a flat white and an oat chai", [("flat", 1), ("chai", 1, "oat")]),
        ("a flat white with oat milk and a chai", [("flat", 1, "oat"), ("chai", 1)]),
        ("a chai and a flat white, both with oat milk", [("chai", 1, "oat"), ("flat", 1, "oat")]),
        ("an espresso shot without milk", [("shot", 1)]),
        (
            "a flat white with oat milk and a flat white with whole milk",
            [("flat", 1, "oat"), ("flat", 1, "whole")],
        ),
        (
            "2 flat whites and 1 flat white with oat milk",
            [("flat", 1, "oat"), ("flat", 2, "whole")],
        ),
    ],
)
def test_a_milk_that_the_text_names_is_not_marked(text: str, lines: Any) -> None:
    assert marks(text, *lines) == [()] * len(lines)


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("a flat white", ("flat", 1, "oat")),
        ("a flat white", ("flat", 1, "none")),
        ("a flat white with oat milk", ("flat", 1)),
        ("a flat white with oat milk", ("flat", 1, "none")),
        ("a flat white without milk", ("flat", 1)),
        ("a flat white, no oat milk", ("flat", 1, "oat")),
        ("a flat white with soy milk", ("flat", 1)),
        ("a flat white with almond milk", ("flat", 1, "oat")),
        ("a dairy free flat white", ("flat", 1, "none")),
        ("a mint tea with oat milk", ("mint", 1)),
        ("a cookie with milk", ("cookie", 1)),
    ],
)
def test_another_milk_than_the_text_s_is_marked(text: str, line: tuple[Any, ...]) -> None:
    assert marks(text, line) == [("milk",)]


def test_a_milk_that_changed_its_drink_is_marked() -> None:
    text = "a flat white with oat milk and a chai"
    assert marks(text, ("flat", 1), ("chai", 1, "oat")) == [("milk",), ("milk",)]
    text = "2 flat whites and 1 flat white with oat milk"
    assert marks(text, ("flat", 2, "oat"), ("flat", 1)) == [("milk",), ("milk",)]
    assert "quantity" in marks(text, ("flat", 3, "oat"), ("flat", 1))[0]


# --- A word that names two products ---------------------------------------------------------------


def shared_words() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for product in MENU.values():
        for word in product.words:
            found.setdefault(word, []).append(product.product_id)
    return {word: ids for word, ids in found.items() if len(ids) > 1}


def test_the_words_that_name_two_products_are_the_record_s() -> None:
    text = ADR.read_text(encoding="utf-8").partition("These words now name two: ")[2]
    assert list(shared_words()) and set(shared_words()) == set(
        re.findall(r"`(\w+)`", text.partition(". #242")[0])
    )


def test_a_word_that_names_two_products_marks_the_line_and_names_the_other() -> None:
    for word, (first, second) in shared_words().items():
        for given, other in ((first, second), (second, first)):
            (line,) = basket(f"2 {word}", (given, 2)).lines
            assert (line.marks, line.others) == (("which",), (other,)), word


@pytest.mark.parametrize(
    ("text", "product_id"),
    [
        # The longest name.
        ("a decaf latte", "siesta"),
        ("a latte, a decaf latte", "siesta"),
        ("Lantern Dark Roast", "dark"),
        ("a lantern dark", "dark"),
        ("Lantern Espresso", "shot"),
        ("Siesta Decaf", "decaf"),
        ("Siesta Decaf Latte", "siesta"),
        ("a matcha latte", "matcha"),
        ("an orchard chai", "chai"),
        ("an anvil espresso", "espresso"),
        # A word beside it.
        ("a bag of decaf", "decaf"),
        ("decaf beans", "decaf"),
        ("a decaf, 1 bag", "decaf"),
        ("a pack of espresso", "espresso"),
        ("espresso grind", "espresso"),
        ("ground espresso", "espresso"),
        ("the orchard roast", "medium"),
        ("a cup of decaf", "siesta"),
        ("a hot decaf", "siesta"),
        ("a decaf, hot please", "siesta"),
        ("an espresso shot", "shot"),
        ("a shot of espresso", "shot"),
        ("an espresso to drink", "shot"),
    ],
)
def test_the_longest_name_or_a_word_beside_it_decides(text: str, product_id: str) -> None:
    others = {each for ids in shared_words().values() if product_id in ids for each in ids}
    if text != "a latte, a decaf latte":
        assert marks(text, (product_id, 1)) == [()]
    for other in others - {product_id}:
        assert "product" in marks(text, (other, 1))[0] or "latte," in text


def test_a_milk_beside_the_word_means_the_drink() -> None:
    assert marks("a decaf with oat milk", ("siesta", 1, "oat")) == [()]
    assert marks("an oat milk decaf", ("siesta", 1, "oat")) == [()]


def test_a_word_beside_one_product_does_not_decide_for_another() -> None:
    text = "a bag of dark roast and a decaf"
    assert marks(text, ("dark", 1), ("decaf", 1)) == [(), ("which",)]
    assert marks("two ground coffee and one decaf", ("ground", 2), ("decaf", 1)) == [(), ("which",)]
    text = "a bag of decaf and 2 hot decafs"
    assert marks(text, ("decaf", 1), ("siesta", 2)) == [(), ()]
    assert marks(text, ("decaf", 2), ("siesta", 1)) == [("quantity",), ("quantity",)]


@pytest.mark.parametrize(
    ("text", "more"),
    [
        ("a decaf and a hot chocolate", []),
        ("a hot chocolate and a decaf", []),
        ("a decaf, a hot chocolate", []),
        ("a decaf with a hot chocolate", []),
        ("a decaf, a hot chocolate, and a mug", [("mug", 1)]),
        ("a mug, a hot chocolate, and a decaf", [("mug", 1)]),
        ("a decaf, a cup of cocoa", []),
        ("a bag of crisps, a decaf", []),
        ("a decaf and a bag", []),
    ],
)
def test_a_word_beside_something_else_does_not_decide(text: str, more: Any) -> None:
    for product_id, other in (("decaf", "siesta"), ("siesta", "decaf")):
        found = {each.product_id: each for each in basket(text, (product_id, 1), *more).lines}
        assert (found[product_id].marks, found[product_id].others) == (("which",), (other,))


@pytest.mark.parametrize(
    ("text", "product_id"),
    [
        ("a decaf, hot", "siesta"),
        ("a decaf, but hot please", "siesta"),
        ("a decaf, hot or iced", "siesta"),
        ("a decaf, in a cup", "siesta"),
        ("a decaf, hot, and a mug", "siesta"),
        ("a decaf, a bag of it", "decaf"),
        ("one bag, decaf", "decaf"),
        ("a hot strong decaf", "siesta"),
    ],
)
def test_a_word_after_a_comma_still_decides(text: str, product_id: str) -> None:
    more = [("mug", 1)] if "mug" in text else []
    assert marks(text, (product_id, 1), *more)[0] == ()


def test_a_word_with_two_meanings_and_no_line_is_missing() -> None:
    assert marks("a cookie and a decaf", ("cookie", 1)) == [("missing",)]
    assert marks("a cookie, no decaf", ("cookie", 1)) == [()]


# --- A follow-up ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "shown", "lines"),
    [
        ("the decaf", ("flat", "siesta", "mint"), [("siesta", 1)]),
        ("ok I'll take the espresso", ("shot", "brew"), [("shot", 1)]),
        ("the first one with oat milk", ("flat", "siesta"), [("flat", 1, "oat")]),
        ("The second, please", ("flat", "siesta"), [("siesta", 1)]),
        ("the 2nd one", ("flat", "siesta"), [("siesta", 1)]),
        ("the third one", ("flat", "siesta", "mint"), [("mint", 1)]),
        ("the last one without milk", ("flat", "chai"), [("chai", 1, "none")]),
        ("3 of the first and 1 of the second", ("mint", "lemon"), [("mint", 3), ("lemon", 1)]),
        (
            "the first one with oat milk, and the decaf too",
            ("flat", "siesta"),
            [("flat", 1, "oat"), ("siesta", 1)],
        ),
        ("one bag of the espresso", ("shot", "brew"), [("shot", 1)]),
    ],
)
def test_a_follow_up_names_products_by_place_and_by_what_was_shown(
    text: str, shown: tuple[str, ...], lines: Any
) -> None:
    assert marks(text, *lines, shown=shown) == [()] * len(lines)


def test_a_place_or_a_word_that_the_products_shown_do_not_settle_is_marked() -> None:
    assert marks("the first one", ("siesta", 1), shown=("flat", "siesta")) == [
        ("product", "missing")
    ]
    assert "product" in marks("the third one", ("siesta", 1), shown=("flat", "siesta"))[0]
    assert "product" in marks("the first one", ("flat", 1))[0]
    assert "product" in marks("wait a second", ("siesta", 1), shown=("flat", "siesta"))[0]
    # Both meanings were shown, or neither.
    assert marks("a latte", ("matcha", 1), shown=("siesta", "matcha")) == [("which",)]
    assert marks("a latte", ("matcha", 1), shown=("mint",)) == [("which",)]


def test_a_follow_up_can_be_a_wish() -> None:
    outcome = decide("something colder", finding(served="iced"), ("flat",))
    assert outcome == wish.choose(Wish(served="iced"))


# --- The words of the record ----------------------------------------------------------------------


def test_the_new_marks_are_table_8_s() -> None:
    table = ADR.read_text(encoding="utf-8").partition("\n**Table 8, ")[2]
    rows = re.findall(r"^\| `(\w+)` \| .+? \| (.+?) \|$", table.partition("\n\nThe ")[0], re.M)
    assert dict(rows) == {each: order.MARKS[each] for each in ("which", "milk", "price")}
    assert list(order.MARKS) == ["product", "quantity", "missing", "which", "milk", "price"]


def test_the_marks_of_a_line_stand_in_their_order() -> None:
    (line,) = basket("two lattes, a mug", ("siesta", 1, "oat")).lines
    assert line.marks == ("quantity", "missing", "which", "milk")
