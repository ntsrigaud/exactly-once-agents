"""The shop's catalogue and the price of an order's lines (ticket 5c.1, #203, AC1)."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from eoa.model import validate
from eoa.services import contract
from eoa.shop import catalogue
from eoa.shop.catalogue import CATALOGUE, Line, LinesRefused, Product, price


def refused(lines: Any, **options: Any) -> str:
    with pytest.raises(LinesRefused) as caught:
        price(lines, **options)
    assert caught.value.reason == catalogue.REASONS[caught.value.code]
    return caught.value.code


# --- The products ---------------------------------------------------------------------------------


def test_it_holds_8_to_12_products_each_with_an_id_a_name_a_line_and_whole_cents() -> None:
    assert 8 <= len(CATALOGUE) <= 12
    for key, product in CATALOGUE.items():
        assert key == product.product_id
        # The model writes the id, on a slow machine at less than two tokens a second.
        assert key.isascii() and key.isalpha() and key.islower() and len(key) <= 8, key
        for text in (product.name, product.description):
            assert text and text == text.strip() and "\n" not in text
        assert type(product.price_cents) is int
        assert 1 <= product.price_cents <= catalogue.TOTAL_MAX_CENTS
        assert product.words
    for field in ("name", "description"):
        assert len({getattr(each, field) for each in CATALOGUE.values()}) == len(CATALOGUE)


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
    other = {"gold": Product("gold", "Gold", "a test's product", cents, ("gold",))}
    if total is None:
        assert refused([Line("gold", quantity)], products=other) == "total_out_of_range"
    else:
        assert price([Line("gold", quantity)], products=other) == total


def test_the_bound_is_the_runs_own() -> None:
    assert catalogue.TOTAL_MAX_CENTS == contract.AMOUNT_CENTS_MAX == validate.BOUND_CENTS


def test_each_refusal_has_a_code_of_its_own_with_a_sentence() -> None:
    assert set(catalogue.REASONS) == {
        "no_lines",
        "too_many_lines",
        "unknown_product",
        "repeated_product",
        "quantity_out_of_range",
        "total_out_of_range",
    }
    assert len(set(catalogue.REASONS.values())) == len(catalogue.REASONS)
    with pytest.raises(ValueError, match="no refusal code 'other'"):
        LinesRefused("other")
