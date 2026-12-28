"""What a customer is in the mood for, and the products chosen for it (ticket 6c.2, #242; ADR 0014,
Sections 5 and 6).

A `Wish` holds only facts of the menu and a highest price. It comes from the model's one call of
`find_products` (`of_call`) or from a request that sends an earlier wish again (`read`). `choose`
then takes at most `PRODUCTS_MAX` products from `eoa.shop.catalogue.MENU`, each with a reason made
of the menu's own words. So no product, price or reason can be shown that the menu does not have,
whatever the model answers.

When nothing fits, one field of the wish is left out and named (`Choice.left_out`): what is then
given is the nearest there is, and no fit. The caffeine and the milk are never left out.

Whether a highest price stands in the customer's text is for `eoa.model.order`, which reads the
text. Standard library only, as that module.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields
from types import MappingProxyType
from typing import Final

from eoa.shop.catalogue import DRINKS, FACTS, GROUPS, MENU, MILKS, Option, Product, option_of

PRODUCTS_MAX: Final = 3
CENTS_MAX: Final = 1_000_000
# The fields of a wish and their values, in the order of ADR 0014, Table 7; `max_cents` is the
# last. `oat` is the one option that can be wished for.
VALUES: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        "group": tuple(GROUPS),
        "served": ("hot", "iced"),
        "strength": ("mild", "medium", "strong"),
        "caffeine": ("yes", "no"),
        "milk": ("yes", "no", "oat"),
        "sweetness": ("no", "little", "sweet"),
    }
)
(_OAT,) = (option for option in MILKS if option.option_id == "oat")
# What a small model writes for a field that the customer did not speak of.
ANY: Final = "any"
# The fields that are left out when nothing fits, one alone, in this order.
_LEFT_OUT: Final = ("sweetness", "strength", "served", "group", "max_cents")


def _valid(field: str, value: object) -> bool:
    if field == "max_cents":
        # `type` and not `isinstance`: True is an int.
        return type(value) is int and 1 <= value <= CENTS_MAX
    return isinstance(value, str) and value in VALUES.get(field, ())


@dataclass(frozen=True)
class Wish:
    """What is asked of a product, None for each field that is not spoken of."""

    group: str | None = None
    served: str | None = None
    strength: str | None = None
    caffeine: str | None = None
    milk: str | None = None
    sweetness: str | None = None
    max_cents: int | None = None

    def __post_init__(self) -> None:
        for field, value in self.asked.items():
            if not _valid(field, value):
                raise ValueError(f"{field} has no value of a wish")

    @property
    def asked(self) -> dict[str, str | int]:
        """The fields that are spoken of, in the order of the class."""
        given = {each.name: getattr(self, each.name) for each in fields(self)}
        return {field: value for field, value in given.items() if value is not None}


def read(given: object) -> Wish | None:
    """The wish that a request sends, or None when it is none: an object with at least one field
    of a wish and no other, each with a value of its own."""
    if not isinstance(given, dict) or not given:
        return None
    if not all(isinstance(field, str) and _valid(field, given[field]) for field in given):
        return None
    return Wish(**given)


def _cents(price: object) -> int | None:
    """A number of dollars in whole cents, or None when it is no price of a wish."""
    # `type` and not `isinstance`: True is an int.
    if type(price) is not int and type(price) is not float:
        return None
    # Before it is multiplied: a float can be finite while its cents are not. NaN is not in here.
    if not 0 < price <= CENTS_MAX // 100:
        return None
    cents = round(price * 100)
    if abs(price * 100 - cents) > 1e-6:
        return None
    return cents if _valid("max_cents", cents) else None


def of_call(arguments: object) -> Wish | None:
    """The wish of `find_products`'s arguments, or None when they have any other form. It may be
    empty: a field with the value `any` is one that was left out."""
    if not isinstance(arguments, dict):
        return None
    given = {field: value for field, value in arguments.items() if value != ANY}
    if "max_cents" in given:  # the model is asked for dollars, under another name
        return None
    if "max_price" in given:
        given["max_cents"] = _cents(given.pop("max_price"))
    return read(given) if given else Wish()


@dataclass(frozen=True)
class Suggestion:
    """A product of the menu, the option it is offered with, and why."""

    product: Product
    option: Option | None
    reason: str


@dataclass(frozen=True)
class Choice:
    """What was understood and what is offered for it. With `left_out`, a field of the wish, no
    product is all of what was asked for, and these are the nearest."""

    wish: Wish
    products: tuple[Suggestion, ...]
    more: int
    left_out: str | None
    marks: tuple[str, ...] = ()


def _fits(product: Product, field: str, value: str | int) -> bool:
    if field == "group":
        return product.group == value
    if field == "max_cents":
        return product.price_cents <= int(value)
    if field == "caffeine" and value == "no":
        return product.facts.caffeine != "yes"  # decaf fits, and its reason says so
    if field == "milk" and value == "oat":
        return any(option.option_id == value for option in product.options)
    return bool(getattr(product.facts, field) == value)


def _fitting(wish: Wish, left_out: str | None) -> list[Product]:
    """The products that fit `wish` but for the field `left_out`, in the order of the menu.

    What is offered without a group follows the wish as asked, not what is left of it: whoever
    asks for something iced wants a drink, also when nothing iced fits.
    """
    asked = {field: value for field, value in wish.asked.items() if field != left_out}
    a_drink = wish.served or wish.strength or wish.caffeine or wish.milk
    unasked = DRINKS if a_drink else DRINKS | {"bakery"}
    return [
        product
        for product in MENU.values()
        if ("group" in asked or product.group in unasked)
        and all(_fits(product, field, value) for field, value in asked.items())
    ]


def _money(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02}"


def _reason(product: Product, wish: Wish, left_out: str | None) -> str:
    """The product's own value for each field of the wish. One without words is passed over."""
    words = []
    for field, value in wish.asked.items():
        if field == "group":
            words.append(GROUPS[product.group])
        elif field == "max_cents":
            limit = _money(int(value))
            above = f"above {limit} at {_money(product.price_cents)}"
            words.append(above if left_out == field else f"within {limit}")
        elif field == "milk" and value == "oat":
            words.append(f"with {_OAT.name}")
        else:
            words.append(FACTS[field][getattr(product.facts, field)])
    told = ", ".join(word for word in words if word)
    return told[:1].upper() + told[1:]


def _offered(wish: Wish, found: list[Product], left_out: str | None) -> Choice:
    shown = tuple(
        Suggestion(
            product,
            option_of(product, "oat" if wish.milk == "oat" else None),
            _reason(product, wish, left_out),
        )
        for product in found[:PRODUCTS_MAX]
    )
    return Choice(wish, shown, len(found) - len(shown), left_out)


def choose(wish: Wish) -> Choice:
    """The products of the menu for `wish`, or the nearest when none is all of it."""
    found = _fitting(wish, None)
    if found:
        return _offered(wish, found, None)
    for field in _LEFT_OUT:
        nearest = _fitting(wish, field) if field in wish.asked else []
        if field == "max_cents":
            nearest.sort(key=lambda product: product.price_cents)
        if nearest:
            return _offered(wish, nearest, field)
    return Choice(wish, (), 0, None)
