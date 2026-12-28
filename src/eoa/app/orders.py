"""What an order of the shop may hold (ADR 0013, Sections 3 and 5; ADR 0014, Sections 2 and 4).

`read` takes the lines and the receipt's address from a request's fields and prices each line
from the menu, or raises `OrderRefusedError` with one code of ADR 0013, Table 7, checks 2 to 9 in
their order, or `unknown_option` between 5 and 6; the first check, the account's consent, is the
route's. No other field is read, so a price or a total in a request changes nothing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, TypeGuard

from eoa.app.proposals import is_proposal_id
from eoa.app.store import OrderLine
from eoa.services.contract import RECIPIENT_MAX_CHARS, RECIPIENT_PATTERN
from eoa.shop.catalogue import MENU, Line, LinesError, option_of, price

_RECIPIENT = re.compile(RECIPIENT_PATTERN)

# An order is a proposal that has lines, and its id is the proposal's.
is_order_id = is_proposal_id


class OrderRefusedError(Exception):
    """These fields are no order: one code of ADR 0013, Table 7, or `unknown_option`. It names no
    value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _given(lines: object) -> list[Line]:
    """The request's lines; the quantities and the options are whatever it holds, for `price` to
    check."""
    if not isinstance(lines, list):
        raise OrderRefusedError("invalid_lines")
    given = []
    for each in lines:
        if not isinstance(each, dict) or not isinstance(each.get("product_id"), str):
            raise OrderRefusedError("invalid_lines")
        quantity: Any = each.get("quantity")
        given.append(Line(each["product_id"], quantity, each.get("option_id")))
    return given


def _stored(line: Line) -> OrderLine:
    """A line that `price` has passed, with the names and the price of this moment."""
    product = MENU[line.product_id]
    option = option_of(product, line.option_id)
    return OrderLine(
        product.product_id,
        product.name,
        product.price_cents,
        line.quantity,
        None if option is None else option.option_id,
        None if option is None else option.name,
    )


def valid_recipient(value: object) -> TypeGuard[str]:
    """Whether `value` is one email address a run takes."""
    return (
        isinstance(value, str)
        and len(value) <= RECIPIENT_MAX_CHARS
        and _RECIPIENT.fullmatch(value) is not None
    )


def read(fields: Mapping[str, Any]) -> tuple[tuple[OrderLine, ...], str]:
    """The lines, each with the menu's names and price of this moment, and the address."""
    given = _given(fields.get("lines"))
    try:
        price(given, MENU)
    except LinesError as error:
        raise OrderRefusedError(error.code) from None
    recipient = fields.get("recipient")
    if not valid_recipient(recipient):
        raise OrderRefusedError("invalid_recipient")
    return tuple(_stored(line) for line in given), recipient
