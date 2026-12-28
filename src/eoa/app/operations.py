"""What the operator of a shop may choose (ADR 0013, Sections 5 and 8).

`read` takes a change of the settings from a request's body, or raises `ChangeRefusedError` with
the code of the first check that fails; the first check of the route, the account's consent, is
the route's own.
"""

from __future__ import annotations

from typing import get_args

from eoa.app.store import Fix, NextFault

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
