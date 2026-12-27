"""The coffee shop's products and the price of an order's lines (ticket 5c.1, #203).

`CATALOGUE` is the one place a price comes from: `price` adds up lines of products and
quantities in whole US cents, or raises `LinesError` with one code. Whoever fills the lines,
the ordering assistant (`eoa.model.order`) or the customer, no price or total is taken from them.

An id is one short word, since the assistant writes it on machines that give 1.3 to 1.7 tokens a
second. `words` are the words and phrases by which a customer's text names the product, for the
marks of `eoa.model.order`. They are narrow on purpose: a word that could mean something else
("cup", "beans", "roast") is left out, because a line whose product the text does not name is
only marked for the customer to check, and a mark too many costs less than one too few.

Standard library only, as `eoa.model.validate`: the evaluation of the assistant
(`experiments/model/evaluate_orders.py`) runs on a host without the project's dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

QUANTITY_MAX: Final = 10
LINES_MAX: Final = 5
# The bound of a run's input, stated also by `eoa.services.contract` and `eoa.model.validate`; a
# test holds the three equal. Today's prices cannot pass it: it is for the prices of tomorrow.
TOTAL_MAX_CENTS: Final = 1_000_000


@dataclass(frozen=True)
class Product:
    """One product of the shop."""

    product_id: str
    name: str
    description: str
    price_cents: int
    words: tuple[str, ...]
    """Lower-case words and phrases that name it, plural forms included."""


@dataclass(frozen=True)
class Line:
    """One line of an order: how many of which product."""

    product_id: str
    quantity: int


CATALOGUE: Final[Mapping[str, Product]] = MappingProxyType(
    {
        product.product_id: product
        for product in (
            Product(
                "dark",
                "Lantern Dark Roast",
                "whole beans, smoky and strong, 250 g bag",
                1450,
                ("lantern", "dark"),
            ),
            Product(
                "medium",
                "Orchard Medium Roast",
                "whole beans, round and sweet, 250 g bag",
                1350,
                ("orchard", "medium"),
            ),
            Product(
                "decaf",
                "Siesta Decaf",
                "whole beans without caffeine, 250 g bag",
                1500,
                ("siesta", "decaf", "decafs", "decaffeinated"),
            ),
            Product(
                "espresso",
                "Anvil Espresso Grind",
                "finely ground coffee for espresso, 250 g bag",
                1400,
                ("anvil", "espresso", "espressos"),
            ),
            Product(
                "ground",
                "Meadow Ground Coffee",
                "ground coffee for filter machines, 250 g bag",
                1250,
                ("meadow", "ground", "filter coffee"),
            ),
            Product(
                "press",
                "Pebble French Press",
                "glass coffee press, 1 litre",
                3200,
                ("pebble", "press", "presses", "french press", "french presses"),
            ),
            Product(
                "filters",
                "Cloud Paper Filters",
                "pack of 100 paper filters",
                650,
                ("cloud", "filter", "filters"),
            ),
            Product(
                "grinder",
                "Acorn Hand Grinder",
                "hand grinder for whole beans",
                4500,
                ("acorn", "grinder", "grinders"),
            ),
            Product(
                "mug",
                "Hearth Stoneware Mug",
                "stoneware mug for the table, 350 ml",
                1200,
                ("hearth", "mug", "mugs"),
            ),
            Product(
                "travel",
                "Comet Travel Mug",
                "steel mug with a lid, 400 ml",
                2400,
                ("comet", "travel", "travel mug", "travel mugs"),
            ),
        )
    }
)

# Why lines are refused, each with the one fixed sentence the customer sees.
REASONS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "no_lines": "There is no product in the order. Please add at least one.",
        "too_many_lines": f"An order holds at most {LINES_MAX} different products.",
        "unknown_product": "The order names a product that this shop does not sell.",
        "repeated_product": "The order names one product twice. Please give it one quantity.",
        "quantity_out_of_range": (
            f"The quantity of a product must be a whole number from 1 to {QUANTITY_MAX}."
        ),
        "total_out_of_range": "The order's total must be from 1 cent to 10000 dollars.",
    }
)


class LinesError(ValueError):
    """These lines are no order: one code of `REASONS`."""

    def __init__(self, code: str) -> None:
        if code not in REASONS:
            raise ValueError(f"no refusal code {code!r} of an order's lines")
        super().__init__(code)
        self.code = code

    @property
    def reason(self) -> str:
        """The fixed sentence the customer reads for this code."""
        return REASONS[self.code]


def price(lines: Sequence[Line], products: Mapping[str, Product] = CATALOGUE) -> int:
    """The total of `lines` in whole cents, or `LinesError`.

    The values of a line are checked and not trusted: they may come from a request or a model.
    """
    if not lines:
        raise LinesError("no_lines")
    if len(lines) > LINES_MAX:
        raise LinesError("too_many_lines")
    seen: set[str] = set()
    total = 0
    for line in lines:
        product = products.get(line.product_id) if type(line.product_id) is str else None
        if product is None:
            raise LinesError("unknown_product")
        if product.product_id in seen:
            raise LinesError("repeated_product")
        seen.add(product.product_id)
        # `type` and not `isinstance`: True is an int.
        if type(line.quantity) is not int or not 1 <= line.quantity <= QUANTITY_MAX:
            raise LinesError("quantity_out_of_range")
        total += line.quantity * product.price_cents
    if not 1 <= total <= TOTAL_MAX_CENTS:
        raise LinesError("total_out_of_range")
    return total
