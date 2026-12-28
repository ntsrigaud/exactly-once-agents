"""The café's menu and the price of an order's lines (tickets 5c.1, #203, and 6c.1, #241; ADR
0014, Sections 1 and 2).

`MENU` is the one place a price comes from: `price` adds up lines of products and quantities in
whole US cents, or raises `LinesError` with one code. Whoever fills the lines, the ordering
assistant (`eoa.model.order`) or the customer, no price or total is taken from them.

Each product has a group and five facts, from which code will choose for a customer's wish (#242).
A drink with milk has the options `MILKS`: a choice costs nothing, and is a part of what a line is.

`CATALOGUE` is the ten products of v0.3.0, which are what the assistant knows until #242: its
prompt is made of them, and its measurement holds for that prompt only.

An id is one short word, since the assistant writes it on machines that give 1.3 to 1.7 tokens a
second. `words` are the words and phrases by which a customer's text names the product, for the
marks of `eoa.model.order`. They are narrow on purpose: a word that could mean something else
("cup", "beans", "roast") is left out, because a line whose product the text does not name is
only marked for the customer to check, and a mark too many costs less than one too few. A few
words name two products of the menu, as "decaf" does; ADR 0014, Section 6, says how each is read.

Standard library only, as `eoa.model.order`: the evaluation of the assistant
(`experiments/model/evaluate_orders.py`) runs on a host without the project's dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from types import MappingProxyType
from typing import Final

QUANTITY_MAX: Final = 10
LINES_MAX: Final = 5
# The bound of a run's input, stated also by `eoa.services.contract`; a test holds the two equal.
# Today's prices cannot pass it: it is for the prices of tomorrow.
TOTAL_MAX_CENTS: Final = 1_000_000


def _words(**values: str) -> Mapping[str, str]:
    return MappingProxyType(values)


# The groups, in the order of the menu, each with its name (ADR 0014, Table 1).
GROUPS: Final[Mapping[str, str]] = _words(
    coffee="Coffee", tea="Tea and other drinks", bakery="Bakery", beans="Beans and gear"
)
DRINKS: Final = frozenset({"coffee", "tea"})
# The values of each fact, each with the words a customer reads. `none` is for a product the
# question does not apply to, and has no words.
FACTS: Final[Mapping[str, Mapping[str, str]]] = MappingProxyType(
    {
        "served": _words(hot="hot", iced="iced", none=""),
        "strength": _words(mild="mild", medium="medium strength", strong="strong", none=""),
        "caffeine": _words(yes="with caffeine", decaf="decaf", no="no caffeine"),
        "milk": _words(yes="with milk", no="no milk"),
        "sweetness": _words(no="not sweet", little="a little sweet", sweet="sweet"),
    }
)


@dataclass(frozen=True)
class Facts:
    """What a choice needs to know of a product: for each question a value of `FACTS`."""

    served: str
    strength: str
    caffeine: str
    milk: str
    sweetness: str

    def __post_init__(self) -> None:
        for each in fields(self):
            if getattr(self, each.name) not in FACTS[each.name]:
                raise ValueError(f"{each.name} has no value of a product")


@dataclass(frozen=True)
class Option:
    """One way to have a product, such as the milk of a drink. It costs nothing."""

    option_id: str
    name: str


# The first is what a drink has when nothing is chosen.
MILKS: Final = (
    Option("whole", "whole milk"),
    Option("oat", "oat milk"),
    Option("none", "no milk"),
)


@dataclass(frozen=True)
class Product:
    """One product of the shop."""

    product_id: str
    name: str
    description: str
    price_cents: int
    words: tuple[str, ...]
    """Lower-case words and phrases that name it, plural forms included."""
    group: str
    facts: Facts

    def __post_init__(self) -> None:
        if self.group not in GROUPS:
            raise ValueError("group is no group of the menu")

    @property
    def options(self) -> tuple[Option, ...]:
        """The options of the product, the default first; none unless it is a drink with milk."""
        return MILKS if self.group in DRINKS and self.facts.milk == "yes" else ()


@dataclass(frozen=True)
class Line:
    """One line of an order: how many of which product, and with which option. No option means
    the default of a product that has some."""

    product_id: str
    quantity: int
    option_id: str | None = None


_GEAR: Final = Facts("none", "none", "no", "no", "no")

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
                "beans",
                Facts("none", "strong", "yes", "no", "no"),
            ),
            Product(
                "medium",
                "Orchard Medium Roast",
                "whole beans, round and sweet, 250 g bag",
                1350,
                ("orchard", "medium"),
                "beans",
                Facts("none", "medium", "yes", "no", "little"),
            ),
            Product(
                "decaf",
                "Siesta Decaf",
                "whole beans without caffeine, 250 g bag",
                1500,
                ("siesta", "decaf", "decafs", "decaffeinated"),
                "beans",
                Facts("none", "mild", "decaf", "no", "no"),
            ),
            Product(
                "espresso",
                "Anvil Espresso Grind",
                "finely ground coffee for espresso, 250 g bag",
                1400,
                ("anvil", "espresso", "espressos"),
                "beans",
                Facts("none", "strong", "yes", "no", "no"),
            ),
            Product(
                "ground",
                "Meadow Ground Coffee",
                "ground coffee for filter machines, 250 g bag",
                1250,
                ("meadow", "ground", "filter coffee"),
                "beans",
                Facts("none", "medium", "yes", "no", "no"),
            ),
            Product(
                "press",
                "Pebble French Press",
                "glass coffee press, 1 litre",
                3200,
                ("pebble", "press", "presses", "french press", "french presses"),
                "beans",
                _GEAR,
            ),
            Product(
                "filters",
                "Cloud Paper Filters",
                "pack of 100 paper filters",
                650,
                ("cloud", "filter", "filters"),
                "beans",
                _GEAR,
            ),
            Product(
                "grinder",
                "Acorn Hand Grinder",
                "hand grinder for whole beans",
                4500,
                ("acorn", "grinder", "grinders"),
                "beans",
                _GEAR,
            ),
            Product(
                "mug",
                "Hearth Stoneware Mug",
                "stoneware mug for the table, 350 ml",
                1200,
                ("hearth", "mug", "mugs"),
                "beans",
                _GEAR,
            ),
            Product(
                "travel",
                "Comet Travel Mug",
                "steel mug with a lid, 400 ml",
                2400,
                ("comet", "travel", "travel mug", "travel mugs"),
                "beans",
                _GEAR,
            ),
        )
    }
)

_MADE_HERE: Final = (
    Product(
        "flat",
        "Harbour Flat White",
        "two short shots under silky milk",
        460,
        ("harbour", "flat white", "flat whites"),
        "coffee",
        Facts("hot", "mild", "yes", "yes", "no"),
    ),
    Product(
        "shot",
        "Lantern Espresso",
        "one short shot, smoky and strong",
        290,
        ("lantern", "espresso", "espressos", "shot", "shots"),
        "coffee",
        Facts("hot", "strong", "yes", "no", "no"),
    ),
    Product(
        "brew",
        "Night Shift Cold Brew",
        "steeped for 18 hours, over ice",
        480,
        ("night shift", "cold brew", "cold brews"),
        "coffee",
        Facts("iced", "strong", "yes", "no", "no"),
    ),
    Product(
        "siesta",
        "Siesta Decaf Latte",
        "decaf coffee with soft milk, full flavour",
        470,
        ("siesta", "decaf", "decafs", "decaffeinated", "latte", "lattes", "decaf latte"),
        "coffee",
        Facts("hot", "mild", "decaf", "yes", "little"),
    ),
    Product(
        "matcha",
        "Fern Matcha Latte",
        "whisked green tea with milk",
        520,
        ("fern", "matcha", "latte", "lattes", "matcha latte", "matcha lattes"),
        "tea",
        Facts("hot", "mild", "yes", "yes", "little"),
    ),
    Product(
        "chai",
        "Orchard Chai",
        "black tea with cardamom, cinnamon and milk",
        490,
        ("orchard", "chai", "chais"),
        "tea",
        Facts("hot", "medium", "yes", "yes", "sweet"),
    ),
    Product(
        "mint",
        "Garden Mint Tea",
        "mint leaves in hot water",
        350,
        ("garden", "mint", "mint tea", "mint teas"),
        "tea",
        Facts("hot", "mild", "no", "no", "no"),
    ),
    Product(
        "lemon",
        "Ripple Lemonade",
        "pressed lemons and sugar, over ice",
        390,
        ("ripple", "lemonade", "lemonades"),
        "tea",
        Facts("iced", "mild", "no", "no", "sweet"),
    ),
    Product(
        "sunrise",
        "Sunrise Croissant",
        "butter croissant, crisp and light",
        340,
        ("sunrise", "croissant", "croissants"),
        "bakery",
        Facts("none", "none", "no", "yes", "little"),
    ),
    Product(
        "cookie",
        "Dune Ginger Cookie",
        "crisp cookie with ginger and brown sugar",
        290,
        ("dune", "ginger", "cookie", "cookies"),
        "bakery",
        Facts("none", "none", "no", "yes", "sweet"),
    ),
)

# All that the shop sells, in the order a customer reads it.
MENU: Final[Mapping[str, Product]] = MappingProxyType(
    {**{product.product_id: product for product in _MADE_HERE}, **CATALOGUE}
)

# Why lines are refused, each with the one fixed sentence the customer sees.
REASONS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "no_lines": "There is no product in the order. Please add at least one.",
        "too_many_lines": f"An order holds at most {LINES_MAX} different products.",
        "unknown_product": "The order names a product that this shop does not sell.",
        "unknown_option": "The order asks for a product in a way that this shop does not make it.",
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


def option_of(product: Product, option_id: object) -> Option | None:
    """The option of `product` that `option_id` names: its default for None, and None when the
    product has no options. `LinesError` for any other value."""
    if option_id is None:
        return product.options[0] if product.options else None
    for option in product.options:
        if option.option_id == option_id:
            return option
    raise LinesError("unknown_option")


def price(lines: Sequence[Line], products: Mapping[str, Product] = CATALOGUE) -> int:
    """The total of `lines` in whole cents, or `LinesError`.

    The values of a line are checked and not trusted: they may come from a request or a model.
    """
    if not lines:
        raise LinesError("no_lines")
    if len(lines) > LINES_MAX:
        raise LinesError("too_many_lines")
    seen: set[tuple[str, Option | None]] = set()
    total = 0
    for line in lines:
        product = products.get(line.product_id) if type(line.product_id) is str else None
        if product is None:
            raise LinesError("unknown_product")
        # The same drink with another milk is another line.
        chosen = (product.product_id, option_of(product, line.option_id))
        if chosen in seen:
            raise LinesError("repeated_product")
        seen.add(chosen)
        # `type` and not `isinstance`: True is an int.
        if type(line.quantity) is not int or not 1 <= line.quantity <= QUANTITY_MAX:
            raise LinesError("quantity_out_of_range")
        total += line.quantity * product.price_cents
    if not 1 <= total <= TOTAL_MAX_CENTS:
        raise LinesError("total_out_of_range")
    return total
