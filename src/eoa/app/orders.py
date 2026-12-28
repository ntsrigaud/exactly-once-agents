"""What an order of the shop may hold (ADR 0013, Sections 3 and 5).

`read` takes the lines and the receipt's address from a request's fields and prices each line
from the catalogue, or raises `OrderRefusedError` with one code of Table 7, checks 2 to 9 in
their order; the first check, the account's consent, is the route's. No other field is read, so
a price or a total in a request changes nothing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, TypeGuard

from eoa.app.proposals import is_proposal_id
from eoa.app.store import OrderLine
from eoa.services.contract import RECIPIENT_MAX_CHARS, RECIPIENT_PATTERN
from eoa.shop.catalogue import CATALOGUE, Line, LinesError, price

_RECIPIENT = re.compile(RECIPIENT_PATTERN)

# An order is a proposal that has lines, and its id is the proposal's.
is_order_id = is_proposal_id


class OrderRefusedError(Exception):
    """These fields are no order: one code of ADR 0013, Table 7. It names no value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _given(lines: object) -> list[Line]:
    """The request's lines; the quantities are whatever it holds, for `price` to check."""
    if not isinstance(lines, list):
        raise OrderRefusedError("invalid_lines")
    given = []
    for each in lines:
        if not isinstance(each, dict) or not isinstance(each.get("product_id"), str):
            raise OrderRefusedError("invalid_lines")
        quantity: Any = each.get("quantity")
        given.append(Line(each["product_id"], quantity))
    return given


def valid_recipient(value: object) -> TypeGuard[str]:
    """Whether `value` is one email address a run takes."""
    return (
        isinstance(value, str)
        and len(value) <= RECIPIENT_MAX_CHARS
        and _RECIPIENT.fullmatch(value) is not None
    )


def read(fields: Mapping[str, Any]) -> tuple[tuple[OrderLine, ...], str]:
    """The lines, each with the catalogue's name and price of this moment, and the address."""
    given = _given(fields.get("lines"))
    try:
        price(given, CATALOGUE)
    except LinesError as error:
        raise OrderRefusedError(error.code) from None
    recipient = fields.get("recipient")
    if not valid_recipient(recipient):
        raise OrderRefusedError("invalid_recipient")
    products = [(CATALOGUE[line.product_id], line.quantity) for line in given]
    lines = tuple(
        OrderLine(product.product_id, product.name, product.price_cents, quantity)
        for product, quantity in products
    )
    return lines, recipient
