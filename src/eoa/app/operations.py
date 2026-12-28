"""What the operator of a shop may choose, and the orders beside their charges (ADR 0013,
Sections 5 and 8).

`read` takes a change of the settings from a request's body, or raises `ChangeRefusedError` with
the code of the first check that fails; the first check of the route, the account's consent, is
the route's own.

`compare` counts the charges of each confirmed order. An order is expected to have exactly one
once its run has ended; before that its charge may still come, so it is in no sum.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import get_args

from eoa.app.store import ENDED, Charge, Fix, NextFault, Order, Run

FIXES = get_args(Fix)
FAULTS = get_args(NextFault)


class ChangeRefusedError(Exception):
    """This body changes no setting: its code. It names no value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def read(body: object) -> tuple[Fix | None, NextFault | None]:
    """The fix and the next failure the body sets, each `None` when the body leaves it out."""
    if not isinstance(body, dict) or not ("fix" in body or "next_fault" in body):
        raise ChangeRefusedError("invalid_request")
    if "fix" in body and body["fix"] not in FIXES:
        raise ChangeRefusedError("invalid_fix")
    if "next_fault" in body and body["next_fault"] not in FAULTS:
        raise ChangeRefusedError("invalid_fault")
    return body.get("fix"), body.get("next_fault")


@dataclass(frozen=True)
class Compared:
    """One confirmed order with its run and how often it was charged."""

    order_id: str
    run: Run
    total_cents: int
    charges: int

    @property
    def ended(self) -> bool:
        return self.run.status in ENDED

    @property
    def over_cents(self) -> int | None:
        """What was charged beyond the total, negative for an order that was not charged."""
        return (self.charges - 1) * self.total_cents if self.ended else None

    @property
    def as_expected(self) -> bool | None:
        return self.charges == 1 if self.ended else None


@dataclass(frozen=True)
class Comparison:
    """The confirmed orders, and the sums over those whose run has ended."""

    rows: tuple[Compared, ...]
    orders: int
    charges: int
    expected_cents: int
    charged_cents: int
    not_ended: int


def compare(orders: Sequence[Order], charges: Sequence[Charge]) -> Comparison:
    """The confirmed ones of `orders`, in the order they were confirmed, beside `charges`, the
    user's statement, which is to be read after `orders`."""
    counted = Counter(charge.order_id for charge in charges)
    rows = [
        Compared(order.order_id, order.run, order.total_cents, counted[order.order_id])
        for order in orders
        if order.run is not None
    ]
    rows.sort(key=lambda row: (row.run.started_at, row.order_id))
    ended = [row for row in rows if row.ended]
    return Comparison(
        rows=tuple(rows),
        orders=len(ended),
        charges=sum(row.charges for row in ended),
        expected_cents=sum(row.total_cents for row in ended),
        charged_cents=sum(row.charges * row.total_cents for row in ended),
        not_ended=len(rows) - len(ended),
    )
