"""The two sides of `args_hash` agree for W1's tools (ticket 4.3, AC7; ADR 0007, Section 2).

The client hashes the arguments as it sends them, the mapping that becomes `"args"` in the
request body, and stores that hash in its intent. A service hashes the arguments it validated,
`args_model.model_validate(args).model_dump()`, and stores that hash in its ledger. Read-back
compares the first with the second, so it compares like with like only while a service's model
dumps, value for value, the arguments it validated. This pins that for the two mappings W1
sends, as the worker's binding builds them (`worker.http_tools`). That the decorated tools send
the same two mappings, and that an intent holds their hash, is in
`tests/unit/runtime/test_worker_binding.py`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from eoa.runtime import worker
from eoa.services.app import ARGS
from eoa.services.ledger import args_hash

AMOUNT_CENTS = 1250
EMAIL = ("customer@example.test", "Payment received", "We charged 1250 cents to your card.")


class Wire:
    """A service client stand-in: it keeps the `args` each call would put on the wire."""

    def __init__(self) -> None:
        self.sent: list[Mapping[str, Any]] = []

    def call(self, run_id: str, args: Mapping[str, Any], key: str | None = None) -> Any:
        self.sent.append(args)
        raise StopSentError


class StopSentError(Exception):
    """Ends a call once its arguments are kept: no reply is needed."""


def wire_args() -> dict[str, Mapping[str, Any]]:
    """The mapping the worker's v0.1.0 binding sends to each service for W1's two calls."""
    payments, email = Wire(), Wire()
    tools = worker.http_tools(payments, email)
    with pytest.raises(StopSentError):
        tools.charge("run-1", AMOUNT_CENTS)
    with pytest.raises(StopSentError):
        tools.notify("run-1", *EMAIL)
    return {"payments": payments.sent[0], "email": email.sent[0]}


@pytest.mark.parametrize("service", ["payments", "email"])
def test_ac7_the_client_hash_of_what_w1_sends_is_the_hash_of_the_service_models_dump(
    service: str,
) -> None:
    sent = wire_args()[service]
    validated = ARGS[service].model_validate(sent).model_dump()
    assert validated == sent
    assert args_hash(sent) == args_hash(validated)


def test_ac7_the_two_mappings_are_those_adr_0007_names() -> None:
    assert wire_args() == {
        "payments": {"amount_cents": AMOUNT_CENTS},
        "email": {"to": EMAIL[0], "subject": EMAIL[1], "body": EMAIL[2]},
    }


def test_ac7_the_hash_is_the_sha_256_of_the_canonical_json_and_ignores_key_order() -> None:
    sent = wire_args()["email"]
    assert args_hash(sent) == args_hash(dict(reversed(list(sent.items()))))
    assert len(args_hash(sent)) == 64 and set(args_hash(sent)) <= set("0123456789abcdef")
