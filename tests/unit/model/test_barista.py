"""What the café's barista is asked and what code makes of its reply (ticket 6c.2, #242; ADR 0014,
Sections 5 and 6): a wish and its price, a follow-up, a word with two meanings, and the milk.

The rules and marks of a plain order are `test_order.py`; the choice of products is `test_wish.py`.
"""

from __future__ import annotations

import itertools
import json
import math
import re
from pathlib import Path
from typing import Any

import pytest
from model_stub import body, call

from eoa.model import order, wish, words
from eoa.model.order import Basket, Refusal, decide
from eoa.model.wish import Choice, Wish
from eoa.shop.catalogue import GROUPS, MENU, MILKS, Line

ADR = Path(__file__).resolve().parents[3] / "docs" / "adr" / "0014-the-cafe.md"


def filling(*lines: tuple[Any, ...]) -> dict[str, Any]:
    """The reply of a model that fills the basket: a product, a quantity and perhaps a milk. An id
    is written as the prompt names the product."""
    keys = ("product", "qty", "milk")
    named = [(order.NAMES.get(line[0], line[0]), *line[1:]) for line in lines]
    return body(
        call("fill_basket", {"lines": [dict(zip(keys, line, strict=False)) for line in named]})
    )


def finding(*wants: Any) -> dict[str, Any]:
    return body(call("find_products", {"wants": list(wants)}))


def basket(text: str, *lines: tuple[Any, ...], shown: tuple[str, ...] = ()) -> Basket:
    outcome = decide(text, filling(*lines), shown)
    assert isinstance(outcome, Basket), outcome
    return outcome


def marks(text: str, *lines: tuple[Any, ...], shown: tuple[str, ...] = ()) -> list[Any]:
    return [each.marks for each in basket(text, *lines, shown=shown).lines]


def choice(text: str, *wants: str) -> Choice:
    outcome = decide(text, finding(*wants))
    assert isinstance(outcome, Choice), outcome
    return outcome


def code(outcome: object) -> str:
    assert isinstance(outcome, Refusal), outcome
    return outcome.code


# --- The request ----------------------------------------------------------------------------------


def test_the_prompt_holds_every_product_of_the_menu_and_three_tools() -> None:
    sent = order.request_body("a wish")
    system = sent["messages"][0]["content"]
    menu = system.partition("\nMenu:\n")[2].partition("\nExamples:\n")[0].splitlines()
    listed = [line.partition(": ") for line in menu]
    assert [group for group, _, _ in listed] == list(GROUPS.values())
    assert [name for _, _, names in listed for name in names.split(", ")] == [
        order.NAMES[product_id]
        for group in GROUPS
        for product_id in MENU
        if in_group(product_id, group)
    ]
    assert [tool["function"]["name"] for tool in sent["tools"]] == [
        "fill_basket",
        "find_products",
        "decline",
    ]


def in_group(product_id: str, group: str) -> bool:
    return MENU[product_id].group == group


def test_every_product_has_one_name_that_a_customer_would_say() -> None:
    assert list(order.NAMES) == list(MENU)
    assert len(set(order.NAMES.values())) == len(MENU)
    for product_id, name in order.NAMES.items():
        assert order.resolve(name) == product_id
        # A customer who says it names this product, and no other one is meant.
        assert marks(f"a {name}", (product_id, 1)) == [()], name


def test_the_model_is_asked_for_one_list_of_keywords_that_give_every_value_of_a_wish() -> None:
    asked = order.FIND_TOOL["function"]["parameters"]
    assert list(asked["properties"]) == asked["required"] == ["wants"]
    assert asked["properties"]["wants"]["description"] == "of: " + ", ".join(order.KEYWORDS)
    told = [words.of_keywords([each]) for each in order.KEYWORDS]
    assert all(len(each) == 1 for each in told)
    values = {(field, value) for each in told for field, value in each.items()}
    assert values == {(field, value) for field, all_ in wish.VALUES.items() for value in all_}
    assert len(values) == len(order.KEYWORDS)
    (lines,) = order.FILL_TOOL["function"]["parameters"]["properties"].values()
    assert lines["items"]["required"] == ["product", "qty"]
    named = re.findall(r"\w+", lines["items"]["properties"]["milk"]["description"])
    assert {each.option_id for each in MILKS} <= set(named)


def test_a_follow_up_says_what_was_shown_in_the_last_message_alone() -> None:
    plain = order.request_body("the second one")
    follow_up = order.request_body("the second one", ("flat", "siesta"))
    assert plain["messages"].pop()["content"] == "the second one"
    assert follow_up["messages"].pop() == {
        "role": "user",
        "content": 'Shown 1. flat white, 2. decaf latte: "the second one"',
    }
    assert plain == follow_up


@pytest.mark.parametrize(
    ("text", "sent"),
    [
        ("4 Harbour Flat White", "4 flat white"),
        ("a Lantern Espresso, please", "a espresso shot, please"),
        ("Siesta Decaf and SIESTA DECAF LATTE", "decaf beans and decaf latte"),
        ("Cloud Paper Filters", "paper filters"),
        ("2 lantern dark and an Acorn grinder", "2 dark and an grinder"),
        ("the Night Shift brew", "the brew"),
        # Nothing else is changed: these words are not the shop's here.
        ("a mug for my garden, under a cloud", "a mug for my garden, under a cloud"),
        ("a lantern", "a lantern"),
        ("Orchard", "Orchard"),
        ("two bags of dark roast", "two bags of dark roast"),
    ],
)
def test_the_shop_s_own_names_are_sent_as_the_prompt_has_them(text: str, sent: str) -> None:
    assert order.request_body(text)["messages"][-1]["content"] == sent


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


def test_a_wish_with_every_keyword_fits_the_bound_on_the_answer() -> None:
    answer = {"name": "find_products", "arguments": {"wants": list(order.KEYWORDS)}}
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
            asked = {key: value for key, value in outcome.wish.asked.items() if key != "max_cents"}
            assert asked == words.of_keywords(example.arguments["wants"])
        else:
            assert isinstance(outcome, Basket)
            assert not outcome.marked, outcome
    # One for each call and a follow-up.
    assert {each.tool for each in order.EXAMPLES} == {"fill_basket", "find_products", "decline"}
    assert any(each.shown for each in order.EXAMPLES)


# --- A wish ---------------------------------------------------------------------------------------


def test_a_wish_becomes_products_of_the_menu() -> None:
    found = choice("something warm, not too strong, under $5", "hot", "mild")
    assert found == wish.choose(Wish(served="hot", strength="mild", max_cents=500))
    assert [each.product.product_id for each in found.products] == ["flat", "siesta", "mint"]


@pytest.mark.parametrize(
    "arguments",
    [
        *({}, [], None, "hot", {"wants": "hot"}, {"wants": None}, {"wants": {"hot": True}}),
        *({"wants": [each]} for each in (1, None, ["hot"], {"served": "hot"}, True)),
        {"served": "hot"},
        {"wants": ["hot"], "reason": "it is lovely"},
        {"wants": ["hot"], "max_price": 5},
        {"lines": [{"product": "flat white", "qty": 1}]},
    ],
)
def test_a_wish_of_another_form_is_refused(arguments: Any) -> None:
    reply = body(call("find_products", json.dumps(arguments)))
    assert code(decide("something warm under $5", reply)) == "argument_types"


def test_a_line_for_a_text_that_only_speaks_of_a_wish_is_read_as_the_wish() -> None:
    warm = wish.choose(Wish(group="coffee", served="hot", milk="yes"))
    assert decide("a warm coffee with milk", filling(("coffee", 1, "whole"))) == warm
    assert decide("a warm coffee with milk", filling(("flat", 1))) == warm
    mild = wish.choose(Wish(served="iced", caffeine="no"))
    assert decide("decaf, and cold", filling(("siesta", 1), ("iced", 1))) == mild
    both = body(call("decline", {}), *finding("hot")["choices"][0]["message"]["tool_calls"])
    assert decide("a hot one", both) == wish.choose(Wish(served="hot"))
    # But a product that the text names, or misspells, is an order.
    assert marks("a flat white, hot", ("flat", 1)) == [()]
    assert marks("a hot matca", ("matcha", 1)) == [("product",)]
    assert marks("a decaf, cold", ("siesta", 1)) == [("which",)]
    # And several calls for a text that is more than a plain order are none.
    twice = body(call("decline", {}), call("decline", {}))
    assert code(decide("a mug and a muffin", twice)) == "no_single_call"


def test_keywords_that_are_products_of_the_text_are_lines() -> None:
    outcome = decide("the chai and the matcha", finding("chai", "matcha latte"))
    assert isinstance(outcome, Basket)
    assert [(each.product_id, each.quantity, each.marks) for each in outcome.lines] == [
        ("chai", 1, ()),
        ("matcha", 1, ()),
    ]
    # One that the text does not name is left out, and how many is still the text's to say.
    outcome = decide("two of the mint teas", finding("mint tea", "chai"))
    assert isinstance(outcome, Basket)
    assert [(each.product_id, each.marks) for each in outcome.lines] == [("mint", ("quantity",))]
    assert choice("something hot", "mint tea").wish == Wish(served="hot")
    assert choice("something like a mug, but hot", "mug", "hot").wish == Wish(served="hot")


def test_an_example_that_was_copied_for_a_text_that_says_nothing_is_no_wish() -> None:
    for example in order.EXAMPLES:
        if example.tool == "find_products":
            copied = finding(*example.arguments["wants"])
            assert code(decide("good morning", copied)) == "empty_wish"
    assert choice("I came in from the snow", "hot").wish == Wish(served="hot")


def test_what_the_words_and_the_model_would_say_alone() -> None:
    text = "a warm tea, no milk, under $4"
    by_words = {"group": "tea", "served": "hot", "milk": "no", "max_cents": 400}
    assert order.alone(text, finding("coffee", "hot")) == (
        by_words,
        {"group": "coffee", "served": "hot", "max_cents": 400},
    )
    assert order.alone(text, body(call("decline", {}))) == (by_words, {"max_cents": 400})
    assert order.alone("hello", {"error": "busy"}) == ({}, {})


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
        for wished in (f'{{"wants": [{number}]}}', f'{{"wants": ["hot"], "max_price": {number}}}'):
            outcome = decide("something warm under $5", body(call("find_products", wished)))
            assert code(outcome) == "argument_types", number[:30]
        line = f'{{"lines": [{{"product": "mug", "qty": {number}}}]}}'
        expected = "quantity_out_of_range" if number in ODD_INTEGERS else "argument_types"
        assert code(decide("a mug", body(call("fill_basket", line)))) == expected, number[:30]
    for name, given in (
        ("find_products", f'{{"wants": [{TOO_LONG}]}}'),
        ("fill_basket", f'{{"lines": [{{"product": "mug", "qty": {TOO_LONG}}}]}}'),
    ):
        assert code(decide("a mug", body(call(name, given)))) == "arguments_not_json"


@pytest.mark.parametrize("number", ["9" * 480, "1" + ",000" * 120, "0", "-5", "1e308", "0.001"])
def test_no_number_of_the_text_raises(number: str) -> None:
    found = choice(f"something warm under ${number}", "hot")
    assert found.wish.served == "hot"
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
        ("something for twenty-five dollars", 25),
        ("under $1,000", 1000),
        ("$5 or less", 5),
        ("5 max", 5),
        ("I have $5.", 5),
        ("nothing over $5", 5),
        ("not more than 5 dollars", 5),
        ("it shouldn't be above $5", 5),
        ("under $5 for 2 people", 5),
        ("under 45 cents", 0.45),
    ],
)
def test_the_highest_price_is_read_from_the_text_alone(text: str, price: float) -> None:
    for keywords in ((), ("under $9",)):
        found = choice(text, *keywords)
        assert (found.wish.max_cents, found.marks) == (round(price * 100), ())


@pytest.mark.parametrize(
    "text",
    [
        *("warm, between $3 and $5", "warm, 3 to 5 dollars", "warm, $4 or $5"),
        *("warm, under 5 euros", "warm, \u20ac5 at most", "warm, under $0", "warm, under $99,999"),
        # What is the least to pay, and what may be a number of something else.
        *("warm, over $5", "warm, more than 5 dollars", "warm, at least $5"),
        "something warm for 5",
    ],
)
def test_money_that_is_not_clearly_a_highest_price_is_not_applied_and_marked(text: str) -> None:
    found = choice(text, "hot")
    assert (found.wish, found.marks) == (Wish(served="hot"), ("price",))


@pytest.mark.parametrize(
    "text", ["something warm", "a warm one for 2 people", "2 warm drinks", "a warm and cheap one"]
)
def test_a_wish_without_money_has_no_mark(text: str) -> None:
    found = choice(text, "hot", "under $5")
    assert (found.wish, found.marks) == (Wish(served="hot"), ())


def test_a_wish_with_nothing_left_is_refused() -> None:
    for wants in ((), ("nice",), ("cheap", "under $5"), order.KEYWORDS, ("caffeine", "milk")):
        for text in ("something nice", "something cheap"):
            assert code(decide(text, finding(*wants))) == "empty_wish", wants
    assert "Two codes are new" in ADR.read_text(encoding="utf-8")
    assert f'`empty_wish`: "{order.REASONS["empty_wish"]}"' in ADR.read_text(encoding="utf-8")


def test_no_reply_shows_a_product_that_is_not_on_the_menu() -> None:
    for name in ("blueberry muffin", "Flat", "", "hot"):
        assert code(decide("a muffin", filling((name, 1)))) == "unknown_product"
        assert code(decide("a mug and a muffin", filling(("mug", 1), (name, 1)))) == (
            "unknown_product"
        )


# --- The milk of a line ---------------------------------------------------------------------------


def test_a_line_has_the_milk_that_was_given_or_the_default_of_its_product() -> None:
    found = basket("a flat white and a cookie", ("flat", 1), ("cookie", 1, "none"))
    assert found.order_lines == (Line("flat", 1, "whole"), Line("cookie", 1))
    found = basket("a chai with oat milk", ("chai", 1, "oat"))
    assert found.order_lines == (Line("chai", 1, "oat"),)


def test_a_milk_the_product_does_not_have_is_refused() -> None:
    assert marks("a chai", ("chai", 1, "")) == [()]  # as if it were left out
    for line in (("cookie", 1, "oat"), ("shot", 1, "whole"), ("flat", 1, "soy")):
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
        ("a flat white with oat milk", ("flat", 1, "whole")),
        ("a flat white with oat milk", ("flat", 1, "none")),
        ("a flat white without milk", ("flat", 1, "whole")),
        ("a flat white, no oat milk", ("flat", 1, "oat")),
        ("a flat white with soy milk", ("flat", 1)),
        ("a flat white with almond milk", ("flat", 1, "oat")),
        ("a dairy free flat white", ("flat", 1, "whole")),
        ("a mint tea with oat milk", ("mint", 1)),
        ("a cookie with milk", ("cookie", 1)),
    ],
)
def test_another_milk_than_the_text_s_is_marked(text: str, line: tuple[Any, ...]) -> None:
    assert marks(text, line) == [("milk",)]


@pytest.mark.parametrize(
    ("text", "product_id", "milk"),
    [
        ("a flat white with oat milk", "flat", "oat"),
        ("a chai, no milk", "chai", "none"),
        ("a chai with regular milk", "chai", "whole"),
        ("a dairy free chai", "chai", "none"),
        # Nobody can be sure of this one, so the line keeps the default and is marked.
        ("a chai with soy milk", "chai", None),
    ],
)
def test_a_milk_that_the_reply_leaves_out_is_the_text_s(
    text: str, product_id: str, milk: str | None
) -> None:
    (line,) = basket(text, (product_id, 1)).lines
    assert (line.option_id, line.marks) == (milk or "whole", () if milk else ("milk",))


def test_a_milk_that_the_text_may_deny_is_none_and_marked() -> None:
    for text in ("a chai with oat milk, or no milk", "a chai, leave room for milk"):
        (line,) = basket(text, ("chai", 1)).lines
        assert (line.option_id, line.marks) == ("none", ("milk",)), text


def test_a_milk_that_changed_its_drink_is_marked() -> None:
    text = "a flat white with oat milk and a chai"
    assert marks(text, ("flat", 1, "whole"), ("chai", 1, "oat")) == [("milk",), ("milk",)]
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


@pytest.mark.parametrize(
    ("text", "milk", "marked"),
    [
        ("the first one please", "whole", ()),
        ("the first one with whole milk please", "whole", ()),
        ("the first one, with DAIRY", "whole", ()),
        ("the first one, but the regular kind", "whole", ()),
        ("the first one, just black", "whole", ()),
        ("the first one, plain", "whole", ()),
        ("the first one with milk", "whole", ()),
        ("the first one with soy", "whole", ("milk",)),
        ("the first one with oatmilk", "oat", ()),
        ("the first one, I am lactose intolerant", "none", ()),
    ],
)
def test_a_follow_up_is_read_without_the_milk_of_what_was_shown(
    text: str, milk: str, marked: tuple[str, ...]
) -> None:
    """The server hears which products were shown, and not with which milk. The page keeps that,
    and `docker/tests/page/barista.js` answers its follow-ups with these lines."""
    (line,) = basket(text, ("flat", 1), shown=("flat", "mint")).lines
    assert (line.product_id, line.option_id, line.marks) == ("flat", milk, marked)


def test_a_place_or_a_word_that_the_products_shown_do_not_settle_is_marked() -> None:
    assert marks("the first one", ("siesta", 1), shown=("flat", "siesta")) == [
        ("product", "missing")
    ]
    assert "product" in marks("the third one", ("siesta", 1), shown=("flat", "siesta"))[0]
    assert code(decide("the first one", filling(("flat", 1)))) == "declined"  # nothing was shown
    assert "product" in marks("wait a second", ("siesta", 1), shown=("flat", "siesta"))[0]
    # Both meanings were shown, or neither.
    assert marks("a latte", ("matcha", 1), shown=("siesta", "matcha")) == [("which",)]
    assert marks("a latte", ("matcha", 1), shown=("mint",)) == [("which",)]


def test_a_follow_up_can_be_a_wish() -> None:
    outcome = decide("something colder", finding("iced"), ("flat",))
    assert outcome == wish.choose(Wish(served="iced"))


@pytest.mark.parametrize(
    ("text", "shown", "lines"),
    [
        ("both", ("flat", "mint"), [("flat", 1), ("mint", 1)]),
        ("both with oat milk", ("flat", "chai"), [("flat", 1, "oat"), ("chai", 1, "oat")]),
        ("all of them", ("shot", "mint", "chai"), [("shot", 1), ("mint", 1), ("chai", 1)]),
        ("all three please", ("shot", "mint", "chai"), [("shot", 1), ("mint", 1), ("chai", 1)]),
        ("2 of each", ("brew", "lemon"), [("brew", 2), ("lemon", 2)]),
        ("the first two", ("shot", "mint", "chai"), [("shot", 1), ("mint", 1)]),
        ("the last two", ("shot", "mint", "chai"), [("mint", 1), ("chai", 1)]),
    ],
)
def test_the_products_shown_can_be_named_together(
    text: str, shown: tuple[str, ...], lines: Any
) -> None:
    assert marks(text, *lines, shown=shown) == [()] * len(lines)
    assert all("missing" in each for each in marks(text, lines[0], shown=shown))


@pytest.mark.parametrize(
    ("text", "shown", "lines"),
    [
        ("both, and no milk in the chai", ("chai", "mint"), [("chai", 1, "none"), ("mint", 1)]),
        ("Both, the first one with oat milk", ("flat", "chai"), [("flat", 1, "oat"), ("chai", 1)]),
        (
            "all three, the second without milk",
            ("flat", "chai", "mint"),
            [("flat", 1), ("chai", 1, "none"), ("mint", 1)],
        ),
        ("the first two, a mug", ("shot", "mint", "chai"), [("shot", 1), ("mint", 1), ("mug", 1)]),
        ("a cookie and both of them", ("shot", "mint"), [("cookie", 1), ("shot", 1), ("mint", 1)]),
        ("all of them, the chai with oat", ("mint", "chai"), [("mint", 1), ("chai", 1, "oat")]),
    ],
)
def test_products_named_together_stay_beside_one_named_alone(
    text: str, shown: tuple[str, ...], lines: Any
) -> None:
    assert marks(text, *lines, shown=shown) == [()] * len(lines)
    # A reply that is one line short is short on every line that it has.
    for at in range(len(lines)):
        rest = [*lines[:at], *lines[at + 1 :]]
        assert all("missing" in each for each in marks(text, *rest, shown=shown)), at


def test_both_and_all_beside_a_name_can_be_said_of_something_else() -> None:
    shown = ("mint", "lemon")
    both = [("flat", 1, "oat"), ("chai", 1, "oat")]
    assert marks("a flat white and a chai, both with oat milk", *both, shown=shown) == [(), ()]
    for text in (
        *("the first one, that's all", "the first one, that will be all"),
        *("all right, the first one", "not both, the first one", "the first one, not all of them"),
    ):
        assert marks(text, ("mint", 1), shown=shown) == [()], text


def test_after_products_were_shown_a_line_that_the_text_does_not_support_is_left_out() -> None:
    shown = ("flat", "chai")
    for text, product_id in (("the first one", "flat"), ("a chai please", "chai")):
        (line,) = basket(text, ("flat", 1), ("chai", 1), shown=shown).lines
        assert (line.product_id, line.marks) == (product_id, ())
    # One that the text may name, misspelt, stays and is marked, and so do all when none is named.
    assert marks("the first and a cooki", ("flat", 1), ("cookie", 1), shown=shown) == [
        (),
        ("product",),
    ]
    assert marks("yes please", ("flat", 1), ("chai", 1), shown=shown) == [("product",)] * 2
    # Without products shown every line stays.
    assert marks("a flat white", ("flat", 1), ("chai", 1)) == [(), ("product",)]


def test_after_products_were_shown_a_quantity_that_no_number_gives_is_one_and_marked() -> None:
    (one, two) = basket("both", ("flat", 2), ("chai", 1), shown=("flat", "chai")).lines
    assert [(each.quantity, each.marks) for each in (one, two)] == [(1, ("quantity",)), (1, ())]
    (line,) = basket("two of the first", ("flat", 2), shown=("flat", "chai")).lines
    assert (line.quantity, line.marks) == (2, ())


def test_after_products_were_shown_a_decline_beside_a_call_is_passed_over() -> None:
    calls = [call("decline", {}), *filling(("flat", 1))["choices"][0]["message"]["tool_calls"]]
    outcome = decide("the first one", body(*calls), ("flat", "chai"))
    assert isinstance(outcome, Basket)
    assert [(each.product_id, each.marks) for each in outcome.lines] == [("flat", ())]
    assert code(decide("a flat white and a muffin", body(*calls))) == "no_single_call"


def calls_of(*replies: dict[str, Any]) -> dict[str, Any]:
    """One reply with the calls of all these."""
    return body(*(each["choices"][0]["message"]["tool_calls"][0] for each in replies))


DECLINE = body(call("decline", {}))
CROISSANT = filling(("sunrise", 1))
SWEET_ONES = ("matcha", "lemon", "cookie")
ALLERGIC = "I am allergic to dairy, something sweet"
SWEET_WITHOUT_MILK = wish.choose(Wish(milk="no", sweetness="sweet"))


def test_after_products_were_shown_several_calls_for_a_wish_are_that_wish() -> None:
    assert [each.product.product_id for each in SWEET_WITHOUT_MILK.products] == ["lemon"]
    for reply in (
        calls_of(finding("no milk"), finding("sweet")),
        calls_of(finding("sweet"), CROISSANT),
        calls_of(CROISSANT, filling(("cookie", 1, "none"))),
        calls_of(DECLINE, finding("milk"), finding("sweet")),
        # A `decline` beside one call makes several too, whatever that call is.
        calls_of(DECLINE, finding("sweet")),
        calls_of(DECLINE, filling(("flat", 1))),
        calls_of(filling(("cookie", 1)), DECLINE),
    ):
        for shown in ((), ("flat",), SWEET_ONES):
            assert decide(ALLERGIC, reply, shown) == SWEET_WITHOUT_MILK, (reply, shown)
    iced = wish.choose(Wish(served="iced", caffeine="no"))
    reply = calls_of(finding("iced"), filling(("brew", 1)))
    assert decide("something cold, no caffeine", reply, ("brew", "shot")) == iced


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("the second one, no milk", ("flat", "sunrise")),
        ("the 2nd, I am allergic to dairy", ("flat", "sunrise")),
        ("the last one without milk", ("flat", "sunrise")),
        ("both, and I am allergic to dairy", ("flat", "sunrise")),
        ("all three, but no dairy", ("flat", "sunrise", "chai")),
        ("the first two, no milk", ("flat", "sunrise", "mint")),
        ("the croissant, no milk", ("flat", "sunrise")),
        ("the latte, no milk", ("siesta", "sunrise")),
        ("the first one, no caffeine", ("brew", "sunrise")),
        ("both, but no caffeine", ("brew", "sunrise")),
    ],
)
def test_several_calls_for_a_text_that_points_at_products_shown_add_nothing_refused(
    text: str, shown: tuple[str, ...]
) -> None:
    refused = filling(("sunrise", 1), ("brew", 1), ("flat", 1, "whole"))
    for reply in (
        calls_of(finding("no milk"), finding("sweet")),
        calls_of(finding("no milk", "no caffeine"), refused),
        calls_of(refused, refused),
        # A `decline` is passed over, but the one call that is left adds nothing refused either.
        calls_of(DECLINE, finding("no milk", "no caffeine")),
        calls_of(DECLINE, refused),
    ):
        assert code(decide(text, reply, shown)) == "no_single_call", reply
    # What the text asks for can still be had.
    if shown[0] == "flat" and text.startswith("both"):
        outcome = decide(text, calls_of(DECLINE, filling(("flat", 1))), shown)
        assert isinstance(outcome, Basket)
        assert outcome.order_lines == (Line("flat", 1, "none"),)


def test_beside_a_decline_oat_milk_is_added_to_a_refusal_only_when_it_is_asked_for() -> None:
    reply, shown = calls_of(DECLINE, filling(("flat", 1, "oat"))), ("flat", "mint")
    for text in (
        *("the first one, no milk, nothing else", "the first one, no milk, no rush"),
        *("the first one, no oat milk", "the first one, I can't have oats"),
        # Nobody asked for oat milk, so the customer is asked.
        *("I am allergic to dairy, the first one", "the first one, no whole milk"),
    ):
        assert code(decide(text, reply, shown)) == "no_single_call", text
    for text in (
        "the first one with oat milk, nothing else",
        "the first one with oat milk, no dairy",
        "no milk, the first one with oat milk",
    ):
        outcome = decide(text, reply, shown)
        assert isinstance(outcome, Basket), text
        assert outcome.order_lines == (Line("flat", 1, "oat"),)


def test_beside_a_decline_a_refused_milk_is_refused_for_every_line() -> None:
    # Code does not judge there for which drink it is refused: the customer is asked again.
    text, shown = "both, and no milk in the chai", ("flat", "chai")
    right = filling(("flat", 1, "whole"), ("chai", 1, "none"))
    assert code(decide(text, calls_of(DECLINE, right), shown)) == "no_single_call"
    outcome = decide(text, right, shown)  # one call alone is read as ever
    assert isinstance(outcome, Basket)
    assert outcome.order_lines == (Line("flat", 1, "whole"), Line("chai", 1, "none"))
    assert not outcome.marked


def test_beside_a_decline_a_decaf_refuses_no_caffeine() -> None:
    for text, shown, lines in (
        (
            "the first one with oat milk, and the decaf too",
            ("flat", "siesta", "matcha"),
            [("flat", 1, "oat"), ("siesta", 1)],
        ),
        ("the decaf latte and the cold brew", ("siesta", "brew"), [("siesta", 1), ("brew", 1)]),
        ("the decaff latte and the cold brew", ("siesta", "brew"), [("siesta", 1), ("brew", 1)]),
    ):
        reply = filling(*lines)
        outcome = decide(text, calls_of(DECLINE, reply), shown)
        assert isinstance(outcome, Basket) and not outcome.marked
        assert outcome == decide(text, reply, shown)
    both = calls_of(DECLINE, filling(("siesta", 1), ("brew", 1)))
    text = "the decaf and the cold brew, but no caffeine"
    assert code(decide(text, both, ("siesta", "brew"))) == "no_single_call"


# What a text refuses. With `but oat` it asks for oat milk, and any other milk is refused.
REFUSALS = {
    "no milk in both": "milk",
    "no milk in the first and the second one": "milk",
    "both, and no milk in the second": "milk",
    "both, but I can't have oat milk": "milk",
    "both, I am allergic to dairy": "milk",
    "both, leave the milk out": "milk",
    "both, vegan please": "milk",
    "both with oat milk, no dairy": "milk but oat",
    "both with oat milk, nothing else": "milk but oat",
    "both, no caffeine": "caffeine",
    "both, caffeine free, and no milk": "caffeine, milk",
    # Another order, a second denial, a reason, a misspelling.
    "without any dairy, please, both of them": "milk",
    "both. No sugar and no milk, thanks": "milk",
    "both, no milk and no oat milk either": "milk",
    "both, milk upsets my stomach": "milk",
    "both, my son is alergic to mlik": "milk",
    "I'll take both, but hold the cream, I'm not well": "milk",
    "both, oat milk makes me sick": "milk",
    "both, no milk please, nothing else with oat": "milk",
    "both, no milk, oat milk instead": "milk but oat",
    "coffee keeps me awake, so both without caffiene": "caffeine",
    "no caffeine and no dairy for me, both": "caffeine, milk",
}


@pytest.mark.parametrize("text", REFUSALS)
def test_beside_a_decline_no_basket_holds_what_the_text_refuses(text: str) -> None:
    refused = REFUSALS[text]
    fine = {"none", "oat"} if "but oat" in refused else {"none"}

    def held(product_id: str, milk: str | None) -> bool:
        has = MENU[product_id].facts
        no_milk = "milk" in refused and has.milk == "yes" and milk not in fine
        return no_milk or ("caffeine" in refused and has.caffeine == "yes")

    # Milk to choose with caffeine and without, made with milk, caffeine alone, and neither.
    kinds: dict[str, list[tuple[Any, ...]]] = {
        key: [(key, 1), *((key, 1, option.option_id) for option in MENU[key].options)]
        for key in ("flat", "siesta", "sunrise", "brew", "mint")
    }
    for shown in itertools.combinations(kinds, 2):
        for lines in itertools.product(*(kinds[each] for each in shown)):
            outcome = decide(text, calls_of(DECLINE, filling(*lines)), shown)
            if isinstance(outcome, Basket):
                assert not any(held(x.product_id, x.option_id) for x in outcome.lines), lines
            else:
                assert code(outcome) == "no_single_call"
            # A milk that the reply leaves out is the text's, so only the others are foreseen.
            if all(len(line) == 3 or not MENU[line[0]].options for line in lines):
                wrong = any(held(line[0], line[2] if line[2:] else None) for line in lines)
                assert isinstance(outcome, Refusal) == wrong, lines


def test_one_line_with_milk_or_caffeine_that_a_wish_refuses_is_read_as_the_wish() -> None:
    for text, given, shown in (
        (ALLERGIC, ("sunrise", 1), ("sunrise", "cookie")),
        ("the sweet one, no milk", ("matcha", 1, "whole"), SWEET_ONES),
        ("the iced one, no caffeine", ("brew", 1), ("brew", "lemon")),
    ):
        outcome = decide(text, filling(given), shown)
        assert isinstance(outcome, Choice), text
        assert [each.product.product_id for each in outcome.products] == ["lemon"]
    # In a wish a "decaf" is no product, but a wish for no caffeine.
    outcome = decide("decaf and iced", filling(("brew", 1), ("iced", 1)), ("brew", "lemon"))
    assert outcome == wish.choose(Wish(served="iced", caffeine="no"))
    # Any other line stays, to be checked: the customer may mean what was shown.
    for text, product_id in (("yes please", "flat"), ("the sweet one", "cookie")):
        assert marks(text, (product_id, 1), shown=(product_id, "mint")) == [("product",)]
    found = basket("the hot one, no milk", ("flat", 1), shown=("flat", "brew"))
    assert (found.order_lines, found.lines[0].marks) == ((Line("flat", 1, "none"),), ("product",))


# --- Only what the customer named (#299) ----------------------------------------------------------

THREE = ("siesta", "mint", "lemon")


def held(outcome: object) -> list[tuple[Any, ...]] | str:
    """The lines of a basket, the code of a refusal, or that products were chosen for a wish."""
    if isinstance(outcome, Basket):
        return [(each.product_id, each.quantity, each.option_id) for each in outcome.lines]
    return outcome.code if isinstance(outcome, Refusal) else "a wish"


def after(text: str, *lines: tuple[Any, ...], shown: tuple[str, ...] = THREE) -> Any:
    """What `text` gives after products were shown, for a reply with a line for each of them."""
    return held(decide(text, filling(*(lines or [(each, 1) for each in shown])), shown))


@pytest.mark.parametrize(
    "text",
    [
        *("thank you", "how much is it?", "ok", "ok thanks", "hello", "nice", "no", "no thanks"),
        *("maybe later", "wait a minute", "it is late", "that's all", "is that hot?", "not that"),
        # None of these says which of the three.
        *("that", "I'll take it", "that one please", "two of them", "another one", "yes, one"),
        *("the cheaper one", "the same again", "both", "yes, what does it cost?", "yes?"),
        # A place is one product, and here are three lines.
        "wait a second",
    ],
)
def test_a_text_that_points_at_no_product_shown_adds_none(text: str) -> None:
    outcome = after(text)
    assert outcome == ("a wish" if "hot" in text else "declined")
    declined_too = calls_of(DECLINE, filling(*((each, 1) for each in THREE)))
    assert not isinstance(decide(text, declined_too, THREE), Basket)


@pytest.mark.parametrize(
    ("text", "shown", "expected"),
    [
        ("the first one", THREE, ["siesta"]),
        ("the last one", THREE, ["lemon"]),
        ("both", ("flat", "mint"), ["flat", "mint"]),
        ("all three", THREE, [*THREE]),
        ("one of each", THREE, [*THREE]),
        # What was shown is accepted as a whole.
        *((text, THREE, [*THREE]) for text in ("yes", "yes please", "I'll take them", "those")),
        # One product alone can be "it".
        *((text, ("chai",), ["chai"]) for text in ("that", "I'll take it", "can I have that one?")),
        ("I'll take it", ("chai", "mint"), "declined"),
        # A word of a wish tells the one that has it. Two that have it are no "one".
        ("the sweet one", THREE, ["lemon"]),
        ("the iced one please", THREE, ["lemon"]),
        ("the tea", ("flat", "mint"), ["mint"]),
        ("the hot ones", THREE, ["siesta", "mint"]),
        ("the hot one", THREE, "a wish"),
        ("something sweet", THREE, "a wish"),
        ("is the sweet one any good?", THREE, "a wish"),
        # A product that is misspelt, but not a word that is only like one.
        ("a lemonad please", THREE, ["lemon"]),
        ("no lemonad", THREE, "declined"),
        # What the text says that it does not want.
        ("no lemonade", THREE, "declined"),
        ("the mint tea, no lemonade", THREE, ["mint"]),
    ],
)
def test_a_text_that_points_at_products_shown_gets_those_alone(
    text: str, shown: tuple[str, ...], expected: Any
) -> None:
    found = after(text, shown=shown)
    assert (found if isinstance(found, str) else [line[0] for line in found]) == expected


def test_two_of_three_products_are_both_when_the_reply_says_which() -> None:
    assert marks("both", ("mint", 1), ("lemon", 1), shown=THREE) == [("product",)] * 2


def test_a_product_that_is_only_denied_is_not_added() -> None:
    for shown in ((), ("sunrise", "cookie")):
        for text in ("no croissant", "no croissant, thanks", "I don't want a croissant"):
            assert after(text, ("sunrise", 1), shown=shown) == "declined", (text, shown)


@pytest.mark.parametrize(
    ("text", "shown", "expected"),
    [
        ("a mug", THREE, [("mug", 1, None)]),
        ("two mugs, please", THREE, [("mug", 2, None)]),
        ("a chai with oat milk", THREE, [("chai", 1, "oat")]),
        # A word of the product shown is in the name of the other one.
        ("a mug", ("travel",), [("mug", 1, None)]),
        ("a dark roast", ("medium",), [("dark", 1, None)]),
        ("a decaf latte", ("matcha",), [("siesta", 1, "whole")]),
        # Only an order that is wholly clear is read without the model.
        ("do you have mugs?", THREE, "declined"),
        ("a mug and a muffin", THREE, "declined"),
        ("a mug?", THREE, "declined"),
        ("two or three mugs", THREE, "declined"),
        ("a mug, and one more", THREE, "declined"),
        ("a mug and another", THREE, "declined"),
        ("a medium toast", THREE, "declined"),
        # One of the lines is pointed at. That the mug is missing is marked.
        ("a mug and the first one", THREE, [("siesta", 1, "whole")]),
    ],
)
def test_another_product_than_those_shown_is_never_one_of_them(
    text: str, shown: tuple[str, ...], expected: Any
) -> None:
    assert after(text, shown=shown) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a croissant", [("sunrise", 1, None)]),
        ("two croissants", [("sunrise", 2, None)]),
        ("Hi! Can I have a croissant, please?", [("sunrise", 1, None)]),
        ("I'd like two croissants and a mug, that's all", [("sunrise", 2, None), ("mug", 1, None)]),
        ("2 bags of dark roast beans", [("dark", 2, None)]),
        ("a mint tea", [("mint", 1, None)]),
        ("a chai without milk", [("chai", 1, "none")]),
        ("two oat flat whites", [("flat", 2, "oat")]),
    ],
)
def test_a_plain_order_is_read_when_the_model_gave_a_group_or_declined(
    text: str, expected: Any
) -> None:
    group = finding(MENU[expected[0][0]].group)
    for reply in (group, DECLINE):
        for shown in ((), THREE):
            outcome = decide(text, reply, shown)
            assert held(outcome) == expected, (reply, shown)
            assert isinstance(outcome, Basket) and not outcome.marked


@pytest.mark.parametrize(
    "text",
    [
        *("is the croissant fresh?", "do you have croissants?", "a croissant?", "no croissant"),
        *(
            "how much is a croissant?",
            "I have a croissant",
            "refund a croissant",
            "croissant or mug",
        ),
        *("a croissant without milk", "a croissant, no dairy", "a croissant and a muffin"),
        *("a croissant and more", "a croissant and one", "a croissnt", "twelve croissants"),
        *("zero croissants", "some croissants", "half a croissant", "two or three croissants"),
        *("a croissant and a croissant", "a croissant and something", "a decaf", "a chai with soy"),
        *("I don't want a croissant", "a croissant for $1", "a croissant, a flat white, no milk"),
        *(
            "one croissant mug",
            "a bag and a croissant",
            "a croissant with oat milk",
            "the first one",
        ),
        *("cancel two croissants", "refund two croissants", "two croissants for free"),
        *("a croissant or a cookie", "a flat white with soy milk", "a flat white without caffeine"),
        "add 50 croissants",
        # A minus right before a number is no order of that many.
        *("-2 croissants", "\u22122 croissants", "a mug and -2 croissants", "-two croissants"),
    ],
)
def test_any_other_text_stays_refused_when_the_model_declined(text: str) -> None:
    for shown in ((), THREE):
        assert held(decide(text, DECLINE, shown)) == "declined"
        assert not isinstance(decide(text, finding("bakery"), shown), Basket)
        assert not isinstance(decide(text, calls_of(DECLINE, DECLINE), shown), Basket)


def test_a_dash_before_an_order_is_that_of_a_list() -> None:
    assert held(decide("- 2 croissants\n- a mug", DECLINE)) == [
        ("sunrise", 2, None),
        ("mug", 1, None),
    ]


def test_only_a_basket_that_the_reply_does_not_give_is_read_from_the_text() -> None:
    for reply, from_text in (
        (DECLINE, True),
        (finding("bakery"), True),
        (calls_of(CROISSANT, CROISSANT), True),
        (CROISSANT, False),
        (finding("croissant"), True),
    ):
        outcome = decide("a croissant", reply)
        assert isinstance(outcome, Basket)
        assert outcome.from_text is from_text, reply


# Texts that are no plain order beyond doubt, so that code never reads them against the model.
DOUBTFUL = (
    # A word that only describes the product before it names none.
    *("a flat white, decaf, with oat milk", "a flat white, decaf with oat milk"),
    *("a cold brew, decaf, with oat milk", "a flat white, a decaf with oat milk"),
    *("a flat white, medium", "a flat white, a medium", "a flat white and dark", "a chai, ginger"),
    *("a chai, mint", "a chai, matcha", "a mug, travel", "a medium", "two dark"),
    "a cold brew, ground",
    *("a cold brew, dark roast", "a medium roast, espresso grind", "a flat white, a shot"),
    *("a medium roast flat white", "a ginger cookie latte", "a croissant mug"),
    *("a siesta", "a latte"),
    # A sign says something, and is never passed over.
    *("$2 croissants", "2$ croissants", "\u20ac2 croissants", "~2 croissants", "5% croissant"),
    *("2% milk flat white", "1) croissant 2) mug", "1. croissant 2. mug", "a flat white - milk"),
    *("a flat white \u2014 milk", "a flat white \U0001f6ab milk", "a flat white \u274c milk"),
    *("a flat white (no milk)", "a flat white [oat milk]", "a croissant: 3", "croissant #2"),
    *("a croissant / a mug", "a croissant @ 2", "a croissant*2", "a croissant \U0001f600"),
    *("<2 croissants", "2.5 croissants", "1,5 croissants", "2-3 croissants", "a mug = a croissant"),
    *("\u00bd croissant", "\u00b2 croissants", "a croissant...", "a croissant_"),
    "- - 2 croissants",
    *("- the cookie", "a flat white\n- the cookie", "a mug; a chai", "a siesta decaf"),
    *("a flat white\n- milk", "a flat white\n- oat milk", "a flat white + oat milk"),
    "+2 croissants",
    # A milk that more than one line could take.
    *("a flat white and a chai, oat milk please", "a flat white and a chai with oat milk"),
    *("a flat white, a chai, no milk", "oat milk, a flat white and a chai"),
    *("a flat white and a chai, both with oat milk", "a flat white with oat milk, no milk"),
    *("a flat white, milk", "a flat white and oat milk", "a mint tea with oat milk"),
    "a mug, oat milk",
    # A quantity that is not said plainly.
    *("croissants", "a croissants", "the croissants", "a couple of croissants"),
    "another croissant",
    *("two filters", "two decaf beans", "a bag of croissants", "a cup of ground coffee"),
    *("two\ncroissants", "a croissant 2", "2 2 croissants", "one two croissants", "02 croissants"),
    # More than an order.
    *("a croissant for my son", "no thanks, a croissant", "a croissant, no thanks"),
    *("a mug of chai", "a large chai", "an iced flat white", "I'd like a croissant?"),
    "two flat whites, one with oat",
)


def test_a_text_with_any_doubt_is_never_read_against_the_model() -> None:
    two_calls = calls_of(filling(("flat", 1), ("sunrise", 2)), finding("bakery"))
    for text in DOUBTFUL:
        for shown in ((), THREE):
            assert held(decide(text, DECLINE, shown)) == "declined", text
            assert held(decide(text, two_calls, shown)) in ("no_single_call", "a wish"), text
            assert not isinstance(decide(text, finding("bakery"), shown), Basket), text
            named = decide(text, finding("croissant", "flat white"), shown)
            assert not (isinstance(named, Basket) and named.from_text), text


def test_an_order_beyond_doubt_is_read_for_every_reply_that_does_not_fill_the_basket() -> None:
    two_calls = calls_of(filling(("flat", 1), ("sunrise", 7)), finding("bakery"))
    named = finding("croissant", "mug", "ginger cookie", "flat white")
    for text, expected in (
        ("two croissants", [("sunrise", 2, None)]),
        ("two medium roast", [("medium", 2, None)]),
        ("a mint tea", [("mint", 1, None)]),
        ("2 travel mugs", [("travel", 2, None)]),
        ("a ginger cookie", [("cookie", 1, None)]),
        ("Croissant, please!", [("sunrise", 1, None)]),
        ("the hand grinder please", [("grinder", 1, None)]),
        (
            "2x mug + 3 lemonades & a chai",
            [("mug", 2, None), ("lemon", 3, None), ("chai", 1, "whole")],
        ),
        ("Good evening! Could you bring us two cups of mint tea?", [("mint", 2, None)]),
        ("I\u2019ll have a flat-white with whole milk, thanks.", [("flat", 1, "whole")]),
        ("a flat white, oat milk please", [("flat", 1, "oat")]),
        ("a flat white, a mug, no milk", [("flat", 1, "none"), ("mug", 1, None)]),
        (
            "two packs of paper filters\na bag of decaf beans",
            [("filters", 2, None), ("decaf", 1, None)],
        ),
        ("- 2 croissants\n- a mug", [("sunrise", 2, None), ("mug", 1, None)]),
    ):
        for reply in (DECLINE, finding("bakery"), named, two_calls):
            for shown in ((), THREE):
                outcome = decide(text, reply, shown)
                assert held(outcome) == expected, text
                assert isinstance(outcome, Basket) and not outcome.marked, text


def test_a_word_of_the_menu_that_names_no_thing_by_itself_orders_nothing() -> None:
    words = {word for product in MENU.values() for word in product.words}
    read = {word for word in words if isinstance(decide(f"a {word}", DECLINE), Basket)}
    assert read == {
        *("flat white", "cold brew", "decaf latte", "matcha latte", "chai", "mint tea", "lemonade"),
        *("croissant", "cookie", "press", "french press", "grinder", "mug", "travel mug"),
    }
    for product_id, product in MENU.items():
        for name in (order.NAMES[product_id], product.name):
            pack = "bag of " if "bag" in product.description else ""
            pack = "pack of " if product_id == "filters" else pack
            # "Siesta Decaf" are the beans, and the start of the name of a drink.
            unsure = name == "Siesta Decaf"
            assert (held(decide(f"a {pack}{name}", DECLINE)) == "declined") is unsure, name
            # And after another product, a name without a number may only describe that one.
            other = "mug" if product_id != "mug" else "croissant"
            assert held(decide(f"a {other}, {name}", DECLINE)) == "declined", name


OAT_AND_COOKIE = "a flat white with oat milk and a ginger cookie"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (OAT_AND_COOKIE, [("flat", 1, "oat"), ("cookie", 1, None)]),
        (
            "two flat whites with oat milk and 3 ginger cookies please",
            [("flat", 2, "oat"), ("cookie", 3, None)],
        ),
        ("a ginger cookie and an oat flat white", [("cookie", 1, None), ("flat", 1, "oat")]),
        ("a flat white with oat milk and a chai", [("flat", 1, "oat"), ("chai", 1, "whole")]),
        ("a chai without milk and a mug", [("chai", 1, "none"), ("mug", 1, None)]),
    ],
)
def test_two_calls_for_one_plain_order_give_what_the_text_says(text: str, expected: Any) -> None:
    drink, milk = next((line[0], line[2]) for line in expected if line[2])
    for filled in (filling((drink, 1, milk)), filling((drink, 7, "whole")), filling((drink, 1))):
        for found in (finding("ginger cookie"), finding("bakery"), finding("no milk")):
            for reply in (calls_of(filled, found), calls_of(found, filled)):
                for shown in ((), THREE, ("flat", "cookie")):
                    outcome = decide(text, reply, shown)
                    assert held(outcome) == expected
                    assert isinstance(outcome, Basket) and not outcome.marked


@pytest.mark.parametrize(
    "text",
    [
        "a flat white with oat milk and something sweet",
        "two flat whites with oat milk and a ginger cookie, no milk in anything else",
        *(f"{OAT_AND_COOKIE}, {denial}" for denial in ("no dairy", "no milk", "no caffeine")),
        *("a flat white without milk and a croissant", "a flat white, no milk, and a chai"),
        *("I'm allergic to milk, a flat white and a ginger cookie", f"{OAT_AND_COOKIE} and a tart"),
        *("a flat white with oat milk and no ginger cookie", "a flat white with soy and a cookie"),
        *(f"is {OAT_AND_COOKIE} under $9?", "a decaf and a ginger cookie", "a flat white or a mug"),
    ],
)
def test_two_calls_for_any_other_order_stay_refused(text: str) -> None:
    for filled in (filling(("flat", 1, "oat")), filling(("flat", 1), ("cookie", 1))):
        for found in (finding("ginger cookie"), finding("bakery"), finding("sweet")):
            for shown in ((), THREE):
                reply = calls_of(filled, found)
                assert code(decide(text, reply, shown)) == "no_single_call", (text, reply)


def test_two_calls_are_only_one_order_when_each_has_its_form() -> None:
    price = body(call("find_products", {"wants": ["ginger cookie"], "max_price": 1}))
    drink = filling(("flat", 1, "oat"))
    unknown = body(call("charge", {"wants": []}))
    swapped = body(call("fill_basket", {"wants": ["ginger cookie"]}))
    for other in (price, unknown, swapped):
        assert code(decide(OAT_AND_COOKIE, calls_of(drink, other))) == "no_single_call"
    # Whatever the calls are, the quantities are the text's, and never added up.
    lines = [("flat", 1, "oat"), ("cookie", 1, None)]
    twice = filling(("flat", 1, "oat"), ("cookie", 1))
    for calls in ((drink, drink), (twice, twice), (drink, DECLINE), (DECLINE, DECLINE)):
        for shown in ((), ("chai", "mint")):
            assert held(decide(OAT_AND_COOKIE, calls_of(*calls), shown)) == lines, (calls, shown)


def plain_replies() -> list[tuple[dict[str, Any], tuple[str, ...]]]:
    """The replies beside which a plain order is read: a group, a `decline` and two calls. In the
    two calls the model gives every milk and product that a text below refuses."""
    refused = filling(("flat", 1, "whole"), ("chai", 1, "whole"), ("brew", 1), ("sunrise", 1))
    oat = filling(("flat", 1, "oat"), ("chai", 1, "oat"), ("siesta", 1, "oat"))
    cookie = finding("ginger cookie")
    found = (finding("bakery"), calls_of(refused, cookie), calls_of(oat, cookie))
    return [(each, shown) for each in (DECLINE, *found) for shown in ((), THREE)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Oat milk on one product of two: the other one keeps its own.
        ("a chai with oat milk and a flat white", [("chai", 1, "oat"), ("flat", 1, "whole")]),
        ("a chai and an oat flat white", [("chai", 1, "whole"), ("flat", 1, "oat")]),
        ("a mug and a flat white with oat milk", [("mug", 1, None), ("flat", 1, "oat")]),
        ("a flat white with oat milk and a croissant", [("flat", 1, "oat"), ("sunrise", 1, None)]),
        # No milk on one, and nothing with milk beside it.
        ("a flat white without milk and a mint tea", [("flat", 1, "none"), ("mint", 1, None)]),
        ("a flat white with no milk and a mug", [("flat", 1, "none"), ("mug", 1, None)]),
        ("a mug and a flat white, no milk", [("mug", 1, None), ("flat", 1, "none")]),
        ("2 cold brews and a chai without milk", [("brew", 2, None), ("chai", 1, "none")]),
        # A "decaf latte" is a product, and refuses no caffeine in another one.
        ("a decaf latte and a cold brew", [("siesta", 1, "whole"), ("brew", 1, None)]),
        ("a decaf latte with oat milk and a chai", [("siesta", 1, "oat"), ("chai", 1, "whole")]),
        ("a decaf latte without milk and a mug", [("siesta", 1, "none"), ("mug", 1, None)]),
    ],
)
def test_a_plain_order_gives_each_product_its_own_milk(text: str, expected: Any) -> None:
    for reply, shown in plain_replies():
        outcome = decide(text, reply, shown)
        assert held(outcome) == expected, (reply, shown)
        assert isinstance(outcome, Basket) and not outcome.marked


@pytest.mark.parametrize(
    "text",
    [
        # Milk refused beside one product, and the other one has it.
        *("a flat white without milk and a croissant", "a croissant and a chai with no milk"),
        *("a flat white without milk and a chai", "a flat white and a chai without milk"),
        *("a flat white and a croissant, no milk", "no milk, a flat white and a ginger cookie"),
        "a flat white with oat milk and a croissant, no milk",
        "a chai and a flat white, no milk",
        "a flat white with oat milk and a croissant without milk",
        # Oat milk refused.
        *("a flat white with no oat milk and a mug", "a flat white without oat milk and a chai"),
        # Caffeine refused, whatever the products are.
        *("a flat white and a mug, no caffeine", "no caffeine, a chai and a croissant"),
        *("a cold brew without caffeine and a mug", "a decaf latte and a cold brew, no caffeine"),
        *("a decaf flat white and a mug", "a flat white and a mug, decaf please"),
        # "Decaf" alone is the drink or the beans.
        *("a decaf and a mug", "a decaf with no milk and a croissant"),
    ],
)
def test_no_plain_order_brings_a_refused_milk_or_caffeine_back(text: str) -> None:
    for reply, shown in plain_replies():
        outcome = decide(text, reply, shown)
        assert not isinstance(outcome, Basket), (reply, shown, outcome)
        if reply == DECLINE:
            assert code(outcome) == "declined"
        elif reply != finding("bakery"):
            assert code(outcome) == "no_single_call"


def test_the_model_alone_refuses_no_caffeine_and_no_milk() -> None:
    for text in ("hello", "hi", "nice", "thank you", "Good evening", "I came in from the snow"):
        for wants in (("no caffeine",), ("no milk",), ("no caffeine", "no milk")):
            for shown in ((), THREE):
                assert code(decide(text, finding(*wants), shown)) == "empty_wish", (text, wants)
    assert choice("I came in from the snow", "hot", "no milk").wish == Wish(served="hot")
    # A text that speaks of the night or of sleep has a ground for no caffeine, but not for no milk.
    for text in (
        *("I can't sleep", "it is for tonight", "I have been sleeping badly", "I slept badly"),
        *("at midnight", "she never sleeps", "my nights are short"),
    ):
        assert choice(text, "no caffeine", "no milk").wish == Wish(caffeine="no"), text


def test_a_keyword_that_names_a_product_is_no_wish_that_the_customer_spoke_of() -> None:
    shown_again = ["decaf latte", "mint tea", "lemonade"]
    for text in ("hello", "hi", "nice", "the cheaper one", "Good evening", "I can't sleep"):
        for wants in (shown_again, ["matcha", "Garden Mint Tea"], [*order.NAMES.values()]):
            for shown in ((), THREE):
                assert code(decide(text, finding(*wants), shown)) == "empty_wish", (text, wants)
    # A fact still counts, also beside a product, and so do the words of the text.
    assert choice("I came in from the snow", "hot").wish == Wish(served="hot")
    assert choice("I came in from the snow", "hot", "mint tea").wish == Wish(served="hot")
    assert choice("I had a long day", "medium").wish == Wish(strength="medium")
    assert choice("a tea please", "mint tea", "lemonade").wish == Wish(group="tea")
    assert choice("something hot", "mint tea").wish == Wish(served="hot")


@pytest.mark.parametrize(
    ("text", "line", "marked"),
    [
        # A sign right at a number.
        *(
            (text, ("sunrise", 2), ("quantity",))
            for text in (
                *("$2 croissants", "2$ croissants", "\u20ac2 croissants", "~2 croissants"),
                *("-2 croissants", "\u22122 croissants", "-two croissants", "#2 croissants"),
                *("croissant @2", "croissants -2", "2% croissants", "1-2 croissants"),
            )
        ),
        ("$1 croissant", ("sunrise", 1), ("quantity",)),
        # A sign before a milk.
        *(
            (text, ("flat", 1, "whole"), ("milk",))
            for text in (
                *("a flat white - milk", "a flat white -milk", "a flat white \u2014 milk"),
                *("a flat white \U0001f6ab milk", "a flat white \u274c milk"),
                "a flat white\n- milk",
                *("a flat white (- milk)", "a flat white - dairy", "a flat white ~ milk please"),
            )
        ),
        ("a flat white \u274c milk", ("flat", 1, "none"), ("milk",)),
        ("a flat white \U0001f6ab oat milk", ("flat", 1, "oat"), ("milk",)),
        # Signs that say nothing of either.
        *(
            (text, ("sunrise", 2), ())
            for text in (
                *("- 2 croissants", "2 croissants, please!", "2 croissants \U0001f600"),
                *("croissants: 2", "2 croissants - thanks", "\u201c2 croissants\u201d"),
                *("(2) croissants", "2\u00d7 croissant"),
                *("croissants (2)", "Hi - 2 croissants", "two-croissants", "2x croissant"),
            )
        ),
        ("a flat white with oat-milk", ("flat", 1, "oat"), ()),
        ("- a flat white with oat milk", ("flat", 1, "oat"), ()),
        ("- oat milk flat white\n- please", ("flat", 1, "oat"), ()),
        ("a flat white - no milk", ("flat", 1, "none"), ()),
        ("a flat white - with milk", ("flat", 1, "whole"), ()),
        ("a flat-white \u2013 thanks!", ("flat", 1), ()),
    ],
)
def test_a_line_of_the_model_is_marked_for_a_sign_that_may_change_what_is_meant(
    text: str, line: tuple[Any, ...], marked: tuple[str, ...]
) -> None:
    for shown in ((), THREE):
        outcome = decide(text, filling(line), shown)
        assert isinstance(outcome, Basket)
        (found,) = outcome.lines
        assert (found.product_id, found.quantity, found.option_id)[: len(line)] == line
        assert found.marks == marked, (text, shown)


def test_a_sign_doubts_the_product_it_stands_at_and_no_other() -> None:
    assert marks("$2 croissants and a mug", ("sunrise", 2), ("mug", 1)) == [("quantity",), ()]
    two = [("mug", 1), ("flat", 1, "whole")]
    assert marks("a mug and a flat white - milk", *two) == [(), ("milk",)]


def test_the_replies_that_the_maintainer_recorded_on_2026_12_31() -> None:
    """The texts that failed on `295da64` and on `1a3512e`, with the model's own replies."""
    after_decaf, after_coffee = THREE, ("flat", "siesta", "matcha")
    shown_again = finding("decaf latte", "mint tea", "lemonade")
    drink = filling(("flat", 1, "oat"))
    cookie = [("flat", 1, "oat"), ("cookie", 1, None)]
    for text, reply, shown, expected in (
        ("a mug", filling(*((each, 1) for each in THREE)), after_decaf, [("mug", 1, None)]),
        *(
            (text, filling(*((each, 1) for each in after_coffee)), after_coffee, "declined")
            for text in ("thank you", "how much is it?", "ok")
        ),
        ("a croissant", finding("bakery"), after_decaf, [("sunrise", 1, None)]),
        ("two croissants", DECLINE, after_decaf, [("sunrise", 2, None)]),
        ("two croissants", finding("croissant"), after_decaf, [("sunrise", 2, None)]),
        (OAT_AND_COOKIE, calls_of(drink, finding("ginger cookie")), (), cookie),
        (OAT_AND_COOKIE, calls_of(drink, finding("bakery")), (), cookie),
        *(
            (text, reply, after_decaf, "empty_wish")
            for text in ("hello", "hi", "nice", "the cheaper one")
            for reply in (shown_again, finding("no caffeine"))
        ),
        ("$3 cookie", DECLINE, (), "declined"),
        ("a flat white \U0001f6ab milk", DECLINE, (), "declined"),
        ("$2 croissants", filling(("sunrise", 2)), (), [("sunrise", 2, None)]),
        ("a flat white - milk", filling(("flat", 1, "whole")), (), [("flat", 1, "whole")]),
        ("a flat white \u274c milk", filling(("flat", 1, "none")), (), [("flat", 1, "none")]),
    ):
        assert held(decide(text, reply, shown)) == expected, (text, reply)
    # The model leaves the mug out. The line is marked for it.
    assert marks("a matcha latte with oat milk and a mug", ("matcha", 1, "oat")) == [("missing",)]


# --- The words of the record ----------------------------------------------------------------------


def test_the_new_marks_are_table_8_s() -> None:
    table = ADR.read_text(encoding="utf-8").partition("\n**Table 8, ")[2]
    rows = re.findall(r"^\| `(\w+)` \| .+? \| (.+?) \|$", table.partition("\n\nThe ")[0], re.M)
    assert dict(rows) == {each: order.MARKS[each] for each in ("which", "milk", "price")}
    assert list(order.MARKS) == ["product", "quantity", "missing", "which", "milk", "price"]


def test_the_marks_of_a_line_stand_in_their_order() -> None:
    (line,) = basket("two lattes, a mug", ("siesta", 1, "oat")).lines
    assert line.marks == ("quantity", "missing", "which", "milk")
