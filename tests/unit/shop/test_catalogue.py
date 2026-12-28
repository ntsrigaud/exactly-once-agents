"""The shop's menu and the price of an order's lines (tickets 5c.1, #203, AC1, and 6c.1, #241;
ADR 0014, Sections 1 and 2)."""

from __future__ import annotations

import dataclasses
import itertools
import re
from pathlib import Path
from typing import Any

import pytest

from eoa.services import contract
from eoa.shop import catalogue
from eoa.shop.catalogue import CATALOGUE, Line, LinesError, Product, price


ADR = Path(__file__).resolve().parents[3] / "docs" / "adr" / "0014-the-cafe.md"


def table(number: int) -> list[list[str]]:
    """The rows of a table of ADR 0014, each as its cells without backticks."""
    text = ADR.read_text(encoding="utf-8").partition(f"\n**Table {number}, ")[2]
    lines = text.partition("\n\n")[2].partition("\n\n")[0].splitlines()
    return [[cell.strip().replace("`", "") for cell in line.split("|")[1:-1]] for line in lines[2:]]


def refused(lines: Any, **options: Any) -> str:
    with pytest.raises(LinesError) as caught:
        price(lines, **options)
    assert caught.value.reason == catalogue.REASONS[caught.value.code]
    return caught.value.code


# --- The menu (#241, AC2) -------------------------------------------------------------------------


def test_the_menu_holds_18_to_20_products_in_four_groups_as_the_adr_lists_them() -> None:
    assert 18 <= len(catalogue.MENU) <= 20
    assert list(catalogue.GROUPS) == ["coffee", "tea", "bakery", "beans"]
    held = [
        [
            each.product_id,
            each.name,
            each.description,
            str(each.price_cents),
            each.group,
            *dataclasses.astuple(each.facts),
        ]
        for each in catalogue.MENU.values()
    ]
    assert held == table(2)
    groups = [each.group for each in catalogue.MENU.values()]
    assert [group for group, _ in itertools.groupby(groups)] == list(catalogue.GROUPS)


def test_the_ten_products_of_v0_3_0_are_among_them_unchanged() -> None:
    prices = {
        "dark": 1450,
        "medium": 1350,
        "decaf": 1500,
        "espresso": 1400,
        "ground": 1250,
        "press": 3200,
        "filters": 650,
        "grinder": 4500,
        "mug": 1200,
        "travel": 2400,
    }
    assert {key: each.price_cents for key, each in CATALOGUE.items()} == prices
    # The assistant's prompt is made of these ten in this order, until #242.
    assert list(CATALOGUE) == list(prices)
    assert all(catalogue.MENU[key] is product for key, product in CATALOGUE.items())


def test_the_values_of_each_fact_and_their_words_are_the_adr_s() -> None:
    def words(cell: str) -> dict[str, str]:
        parts = [part.partition(": ") for part in cell.split("; ")]
        return {value: said for value, _, said in parts}

    facts = catalogue.FACTS
    rows = {fact: words(cell) for fact, cell in table(1)}
    assert rows == {"group": dict(catalogue.GROUPS), **{key: dict(facts[key]) for key in facts}}
    # Each product has a value for each, and `none` stands where the question does not apply.
    assert [each.name for each in dataclasses.fields(catalogue.Facts)] == list(facts)
    for product in catalogue.MENU.values():
        drink = product.group in ("coffee", "tea")
        assert (product.facts.served != "none") == drink, product.product_id


GOOD = {
    "served": "hot",
    "strength": "mild",
    "caffeine": "no",
    "milk": "no",
    "sweetness": "no",
}


@pytest.mark.parametrize("fact", GOOD)
def test_a_product_with_a_fact_missing_or_unknown_is_refused(fact: str) -> None:
    make: Any = catalogue.Facts
    assert make(**GOOD)
    with pytest.raises(TypeError, match=fact):
        make(**{key: value for key, value in GOOD.items() if key != fact})
    for value in ("", "lukewarm", None):
        with pytest.raises(ValueError, match=fact):
            make(**{**GOOD, fact: value})


def test_a_product_without_facts_or_with_an_unknown_group_is_refused() -> None:
    make: Any = Product
    gold = ("gold", "Gold", "a test's product", 1, ("gold",))
    facts = catalogue.Facts(**GOOD)
    assert make(*gold, "tea", facts)
    with pytest.raises(TypeError, match="facts"):
        make(*gold, "tea")
    with pytest.raises(TypeError, match="group"):
        make(*gold)
    with pytest.raises(ValueError, match="group"):
        make(*gold, "gear", facts)


def test_the_words_that_name_two_products_are_those_the_adr_lists() -> None:
    named: dict[str, list[str]] = {}
    for product in catalogue.MENU.values():
        assert len(set(product.words)) == len(product.words)
        for word in product.words:
            assert word == word.casefold()
            named.setdefault(word, []).append(product.product_id)
    line = next(
        each for each in ADR.read_text(encoding="utf-8").splitlines() if "now name two:" in each
    )
    listed = line.partition("now name two:")[2].partition(". ")[0]
    assert {word for word, ids in named.items() if len(ids) > 1} == set(
        re.findall(r"`(\w+)`", listed)
    )
    assert max(len(ids) for ids in named.values()) == 2


# --- The milk of a drink (#241, AC3) --------------------------------------------------------------


def test_a_drink_with_milk_has_the_three_options_and_no_other_product_has_any() -> None:
    assert [[each.option_id, each.name] for each in catalogue.MILKS] == table(3)
    having = {key for key, each in catalogue.MENU.items() if each.options}
    assert having == {"flat", "siesta", "matcha", "chai"}
    assert all(catalogue.MENU[key].options == catalogue.MILKS for key in having)


@pytest.mark.parametrize("option_id", ["whole", "oat", "none", None])
def test_the_choice_of_milk_costs_nothing_and_none_is_the_first(option_id: str | None) -> None:
    line = Line("flat", 2, option_id)
    assert price([line], catalogue.MENU) == 920
    chosen = catalogue.option_of(catalogue.MENU["flat"], option_id)
    assert chosen is not None
    assert chosen.option_id == (option_id or "whole")
    assert catalogue.option_of(catalogue.MENU["mint"], None) is None


@pytest.mark.parametrize(
    ("product_id", "option_id"),
    [
        *(("flat", each) for each in ("soy", "", "Oat", "oat ", 1, True, ["oat"], {})),
        # Every option of a product without options, "no milk" among them.
        *(("shot", each) for each in ("whole", "oat", "none", "")),
        ("cookie", "whole"),
        ("mug", "none"),
    ],
)
def test_an_option_the_product_does_not_have_is_refused(product_id: str, option_id: Any) -> None:
    assert refused([Line(product_id, 1, option_id)], products=catalogue.MENU) == "unknown_option"


def test_the_same_drink_with_another_milk_is_another_line() -> None:
    lines = [Line("flat", 1, each) for each in ("whole", "oat", "none")]
    assert price(lines, catalogue.MENU) == 1380
    for twice in ([lines[1], lines[1]], [Line("flat", 1), lines[0]], [lines[0], Line("flat", 1)]):
        assert refused(twice, products=catalogue.MENU) == "repeated_product"
    # The checks of one line: its product, its option, whether it is repeated, its quantity.
    wrong = [Line("flat", 1), Line("flat", 0, "soy")]
    assert refused(wrong, products=catalogue.MENU) == "unknown_option"
    assert refused([Line("latte", 0, "soy")], products=catalogue.MENU) == "unknown_product"
    assert refused([Line("flat", 1), Line("flat", 0)], products=catalogue.MENU) == (
        "repeated_product"
    )


# --- The products ---------------------------------------------------------------------------------


def test_each_product_has_an_id_a_name_a_line_and_whole_cents() -> None:
    products = catalogue.MENU
    for key, product in products.items():
        assert key == product.product_id
        # The model writes the id, on a slow machine at less than two tokens a second.
        assert key.isascii() and key.isalpha() and key.islower() and len(key) <= 8, key
        for text in (product.name, product.description):
            assert text and text == text.strip() and "\n" not in text
        assert type(product.price_cents) is int
        assert 1 <= product.price_cents <= catalogue.TOTAL_MAX_CENTS
        assert product.words
    for field in ("name", "description"):
        assert len({getattr(each, field) for each in products.values()}) == len(products)


def test_it_holds_products_that_are_easy_to_confuse() -> None:
    names = [product.name for product in CATALOGUE.values()]
    assert sum("Roast" in name for name in names) >= 2
    assert sum("Mug" in name for name in names) >= 2


def test_it_is_immutable() -> None:
    entries: Any = CATALOGUE
    product: Any = CATALOGUE["dark"]
    with pytest.raises(TypeError):
        entries["dark"] = CATALOGUE["medium"]
    with pytest.raises(TypeError):
        del entries["dark"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        product.price_cents = 1
    assert isinstance(product.words, tuple)
    line: Any = Line("dark", 1)
    with pytest.raises(dataclasses.FrozenInstanceError):
        line.quantity = 2


# --- The price ------------------------------------------------------------------------------------


def test_the_price_of_the_lines_is_their_sum_in_whole_cents() -> None:
    dark, mug = CATALOGUE["dark"].price_cents, CATALOGUE["mug"].price_cents
    total = price([Line("dark", 2), Line("mug", 10)])
    assert type(total) is int
    assert total == 2 * dark + 10 * mug
    for key, product in CATALOGUE.items():
        for quantity in range(1, 11):
            assert price([Line(key, quantity)]) == quantity * product.price_cents


def test_five_lines_are_priced_and_a_sixth_is_refused() -> None:
    lines = [Line(key, 1) for key in list(CATALOGUE)[:6]]
    assert price(lines[:5]) == sum(CATALOGUE[each.product_id].price_cents for each in lines[:5])
    assert refused(lines) == "too_many_lines"


def test_no_line_is_refused() -> None:
    assert refused([]) == "no_lines"


@pytest.mark.parametrize("product_id", ["", "Dark", "dark ", "latte", "medium roast", None, 1, []])
def test_an_unknown_product_is_refused(product_id: Any) -> None:
    assert refused([Line(product_id, 1)]) == "unknown_product"


def test_a_product_given_twice_is_refused() -> None:
    assert refused([Line("dark", 1), Line("mug", 1), Line("dark", 2)]) == "repeated_product"


@pytest.mark.parametrize("quantity", [0, -1, 11, 10**30, 1.0, 1.5, True, "2", None])
def test_a_quantity_that_is_no_integer_from_1_to_10_is_refused(quantity: Any) -> None:
    assert refused([Line("dark", quantity)]) == "quantity_out_of_range"


@pytest.mark.parametrize(
    ("cents", "quantity", "total"),
    [(1, 1, 1), (100_000, 10, 1_000_000), (0, 1, None), (100_001, 10, None), (-5, 1, None)],
)
def test_the_total_stays_in_the_runs_bound(cents: int, quantity: int, total: int | None) -> None:
    """No order of today's catalogue can pass the bound, so other prices are given here."""
    facts = catalogue.Facts(**GOOD)
    other = {"gold": Product("gold", "Gold", "a test's product", cents, ("gold",), "tea", facts)}
    if total is None:
        assert refused([Line("gold", quantity)], products=other) == "total_out_of_range"
    else:
        assert price([Line("gold", quantity)], products=other) == total


def test_the_bound_is_the_runs_own() -> None:
    assert catalogue.TOTAL_MAX_CENTS == contract.AMOUNT_CENTS_MAX


def test_each_refusal_has_a_code_of_its_own_with_a_sentence() -> None:
    assert set(catalogue.REASONS) == {
        "no_lines",
        "too_many_lines",
        "unknown_product",
        "unknown_option",
        "repeated_product",
        "quantity_out_of_range",
        "total_out_of_range",
    }
    assert len(set(catalogue.REASONS.values())) == len(catalogue.REASONS)
    with pytest.raises(ValueError, match="no refusal code 'other'"):
        LinesError("other")
