"""A wish and the products chosen for it, `eoa.model.wish` (ticket 6c.2, #242; ADR 0014, Sections
5 and 6). Every wish there is, but for the prices, is tried: they are few enough.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from eoa.model import wish as wishes
from eoa.model.wish import Choice, Wish, choose
from eoa.shop.catalogue import FACTS, GROUPS, MENU

ADR = Path(__file__).resolve().parents[3] / "docs" / "adr" / "0014-the-cafe.md"
# Below every price, at some of them, in between, and above every one.
PRICES = (None, 100, 290, 475, 1300, 1_000_000)


def every_wish() -> Iterator[Wish]:
    values = [(None, *each) for each in wishes.VALUES.values()]
    for given in itertools.product(*values, PRICES):
        yield Wish(**dict(zip((*wishes.VALUES, "max_cents"), given, strict=True)))


def ids(choice: Choice) -> list[str]:
    return [each.product.product_id for each in choice.products]


def reasons(choice: Choice) -> list[str]:
    return [each.reason for each in choice.products]


# --- What a wish may be ---------------------------------------------------------------------------


def test_the_fields_and_their_values_are_table_7_s_in_its_order() -> None:
    text = ADR.read_text(encoding="utf-8").partition("\n**Table 7, ")[2].partition("\n\n- ")[0]
    rows = re.findall(r"^\| `(\w+)` \| (.+?) \| ", text, re.M)
    assert [field for field, _ in rows] == [*wishes.VALUES, "max_cents"]
    listed = {field: tuple(re.findall(r"`(\w+)`", values)) for field, values in rows[:-1]}
    assert listed == dict(wishes.VALUES)
    assert rows[-1][1] == f"A whole number, 1 to {wishes.CENTS_MAX:,}"


def test_a_wish_is_read_from_the_fields_it_has() -> None:
    given = {"max_cents": 500, "strength": "mild", "served": "hot"}
    read = wishes.read(given)
    assert read == Wish(served="hot", strength="mild", max_cents=500)
    assert read is not None
    assert list(read.asked.items()) == [("served", "hot"), ("strength", "mild"), ("max_cents", 500)]


@pytest.mark.parametrize(
    "given",
    [
        *(None, [], "hot", 7, {}, ["served"]),
        {"served": "none"},
        {"served": "any"},
        {"served": None},
        {"served": ["hot"]},
        {"served": "hot", "price": 5},
        {"max_price": 5},
        {"milk": "whole"},
        {"caffeine": "decaf"},
        *({"max_cents": each} for each in (0, -1, 1_000_001, 5.0, True, "500", None, "any")),
    ],
)
def test_any_other_object_is_no_wish(given: Any) -> None:
    assert wishes.read(given) is None


@pytest.mark.parametrize("given", [{"served": "lukewarm"}, {"max_cents": 0}, {"max_cents": True}])
def test_a_wish_with_another_value_cannot_be_made(given: Any) -> None:
    with pytest.raises(ValueError, match="no value of a wish"):
        Wish(**given)


# --- The call of the model ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "wish"),
    [
        ({"served": "hot", "max_price": 5}, Wish(served="hot", max_cents=500)),
        ({"max_price": 4.5}, Wish(max_cents=450)),
        ({"max_price": 4.99}, Wish(max_cents=499)),
        ({}, Wish()),
        # A small model tends to fill every field.
        (dict.fromkeys((*wishes.VALUES, "max_price"), "any"), Wish()),
        ({"group": "any", "milk": "oat"}, Wish(milk="oat")),
    ],
)
def test_the_arguments_of_the_call_become_a_wish(arguments: Any, wish: Wish) -> None:
    assert wishes.of_call(arguments) == wish


@pytest.mark.parametrize(
    "arguments",
    [
        *(None, [], "any"),
        {"served": "warm"},
        {"served": ""},
        {"served": None},
        {"caffeine": False},
        {"max_cents": 500},
        {"product": "flat"},
        {"served": "hot", "reason": "it is nice"},
        *(
            {"max_price": each}
            for each in (0, -5, True, "5", None, [5], 10_001, 4.999, float("nan"), float("inf"))
        ),
        {"max_price": 10**400},
    ],
)
def test_arguments_of_another_form_become_none(arguments: Any) -> None:
    assert wishes.of_call(arguments) is None


# --- The choice -----------------------------------------------------------------------------------


def fits(product_id: str, field: str, value: Any) -> bool:
    """Table 7's last column, read from the menu apart from the code under test."""
    product = MENU[product_id]
    facts = product.facts
    if field == "group":
        return product.group == value
    if field == "max_cents":
        return product.price_cents <= value
    if field == "caffeine":
        return facts.caffeine in (("no", "decaf") if value == "no" else ("yes",))
    if field == "milk" and value == "oat":
        return product_id in ("flat", "siesta", "matcha", "chai")
    return bool(getattr(facts, field) == value)


def test_every_wish_gets_products_that_fit_it_or_the_nearest_with_what_was_left_out() -> None:
    count = 0
    for wish in every_wish():
        if not wish.asked:
            continue
        count += 1
        choice = choose(wish)
        found = ids(choice)
        assert len(found) == len(set(found)) <= 3
        assert choice.more == 0 or (len(found) == 3 and choice.more > 0)
        kept = {key: value for key, value in wish.asked.items() if key != choice.left_out}
        for each in found:
            assert all(fits(each, *asked) for asked in kept.items()), (wish, each)
        if choice.left_out is None:
            if not found:
                assert not [
                    each
                    for each in MENU
                    if all(fits(each, *asked) for asked in wish.asked.items())
                    and (wish.group or MENU[each].group in ("coffee", "tea"))
                ]
        else:
            assert choice.left_out in wish.asked
            assert choice.left_out not in ("caffeine", "milk")
            # Nearest products are no fit, whatever they are.
            left = choice.left_out
            assert not any(fits(each, left, wish.asked[left]) for each in found), (wish, found)
    assert count > 10_000


def test_every_reason_is_true_of_its_product_and_made_of_the_menu_s_words() -> None:
    for wish in every_wish():
        choice = choose(wish) if wish.asked else Choice(wish, (), 0, None)
        for each in choice.products:
            product, facts = each.product, each.product.facts
            assert MENU[product.product_id] is product
            assert each.reason and each.reason[0] == each.reason[0].upper()
            words = []
            for field, value in wish.asked.items():
                if field == "group":
                    words.append(GROUPS[product.group])
                elif field == "milk" and value == "oat":
                    words.append("with oat milk")
                elif field == "max_cents":
                    limit, price = f"${value / 100:,.2f}", f"${product.price_cents / 100:,.2f}"
                    above = choice.left_out == "max_cents"
                    words.append(f"above {limit} at {price}" if above else f"within {limit}")
                else:
                    words.append(FACTS[field][getattr(facts, field)])
            told = ", ".join(word for word in words if word)
            assert each.reason == told[0].upper() + told[1:], wish


def test_the_option_is_the_oat_milk_that_was_asked_for_or_the_default() -> None:
    for wish in every_wish():
        for each in choose(wish).products if wish.asked else ():
            if not each.product.options:
                assert each.option is None
            else:
                assert each.option is not None
                assert each.option.option_id == ("oat" if wish.milk == "oat" else "whole")


def in_order(choice: Choice) -> list[str]:
    order, by_price = list(MENU), choice.left_out == "max_cents"
    return sorted(
        ids(choice),
        key=lambda each: (MENU[each].price_cents if by_price else 0, order.index(each)),
    )


def test_products_are_in_the_order_of_the_menu_but_the_nearest_by_price() -> None:
    for wish in every_wish():
        if wish.asked:
            choice = choose(wish)
            assert ids(choice) == in_order(choice)


def test_without_a_group_no_beans_and_the_bakery_only_for_what_can_be_eaten() -> None:
    for wish in every_wish():
        if not wish.asked or (wish.group is not None and choose(wish).left_out != "group"):
            continue
        groups = {each.product.group for each in choose(wish).products}
        assert "beans" not in groups, wish
        if wish.served or wish.strength or wish.caffeine or wish.milk:
            assert "bakery" not in groups, wish
    assert "cookie" in ids(choose(Wish(sweetness="sweet")))


# The examples of ADR 0014, Section 6, and what its rules say of a few more.
@pytest.mark.parametrize(
    ("wish", "products", "more", "left_out", "told"),
    [
        (
            Wish(served="hot", strength="mild", max_cents=500),
            ["flat", "siesta", "mint"],
            0,
            None,
            ["Hot, mild, within $5.00"] * 3,
        ),
        (
            Wish(served="hot", max_cents=500),
            ["flat", "shot", "siesta"],
            2,
            None,
            ["Hot, within $5.00"] * 3,
        ),
        (Wish(served="iced", max_cents=300), ["shot"], 0, "served", ["Hot, within $3.00"]),
        (Wish(group="bakery", served="hot"), ["sunrise", "cookie"], 0, "served", ["Bakery"] * 2),
        (
            Wish(group="bakery", max_cents=200),
            ["cookie", "sunrise"],
            0,
            "max_cents",
            ["Bakery, above $2.00 at $2.90", "Bakery, above $2.00 at $3.40"],
        ),
        (
            Wish(group="coffee", caffeine="no", milk="no"),
            ["mint", "lemon"],
            0,
            "group",
            ["Tea and other drinks, no caffeine, no milk"] * 2,
        ),
        (
            Wish(served="hot", caffeine="no"),
            ["siesta", "mint"],
            0,
            None,
            ["Hot, decaf", "Hot, no caffeine"],
        ),
        (
            Wish(milk="oat", sweetness="sweet"),
            ["chai"],
            0,
            None,
            ["With oat milk, sweet"],
        ),
        # Nothing is all of it, and no single field helps.
        (Wish(caffeine="yes", milk="yes", served="iced", max_cents=100), [], 0, None, []),
    ],
)
def test_the_examples_of_the_record(
    wish: Wish, products: list[str], more: int, left_out: str | None, told: list[str]
) -> None:
    choice = choose(wish)
    assert (ids(choice), choice.more, choice.left_out) == (products, more, left_out)
    assert reasons(choice) == told
    assert (choice.wish, choice.marks) == (wish, ())
