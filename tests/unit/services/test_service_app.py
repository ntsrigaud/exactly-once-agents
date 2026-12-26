"""The payments and email services over HTTP (ticket 2.1, AC1 and AC2), on a memory ledger.

Each request goes through the app `eoa.services.app.create_app` builds, the one the service
process serves, with Starlette's in-process test client. The `lost_reply` fault over a real
socket is `test_lost_reply.py`.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from eoa.services import contract, email, ledger, payments
from eoa.services.app import create_app
from eoa.services.ledger import Effect, MemoryLedger

ARGS: dict[str, dict[str, Any]] = {
    "payments": {"amount_cents": 1250},
    "email": {
        "to": "customer@example.test",
        "subject": "Payment received",
        "body": "We charged 1250 cents to your card.",
    },
}
KEY = contract.IDEMPOTENCY_HEADER


class Service:
    def __init__(self, name: str) -> None:
        self.name = name
        self.ledger = MemoryLedger(contract.TOOLS[name])
        self.client = TestClient(create_app(name, self.ledger))

    def call(
        self, run_id: str = "r-1", key: str | None = None, args: dict[str, Any] | None = None
    ) -> Any:
        headers = {KEY: key} if key is not None else {}
        return self.client.post(
            contract.EFFECTS_PATH,
            headers=headers,
            json={"run_id": run_id, "args": args or ARGS[self.name]},
        )

    def set_variants(self, run_id: str = "r-1", **variants: Any) -> Any:
        return self.client.put(contract.VARIANTS_PATH.format(run_id=run_id), json=variants)

    def read_back(self, key: str, run_id: str = "r-1") -> Any:
        return self.client.get(contract.EFFECTS_PATH, params={"run_id": run_id, "key": key})


@pytest.fixture(params=contract.SERVICES)
def service(request: pytest.FixtureRequest) -> Iterator[Service]:
    svc = Service(request.param)
    with svc.client:
        yield svc


def test_the_service_modules_name_their_ledger_tool() -> None:
    assert payments.TOOL == contract.TOOLS["payments"] == "payments.charge"
    assert email.TOOL == contract.TOOLS["email"] == "email.send"


# --- AC1: one ledger row per call, with every column -----------------------------------------


def test_a_call_writes_exactly_one_ledger_row_with_every_column(service: Service) -> None:
    reply = service.call(key="k-1")
    assert reply.status_code == 200, reply.text
    rows = service.ledger.effects("r-1")
    assert len(rows) == 1
    row = rows[0]
    assert row.tool == contract.TOOLS[service.name]
    assert row.args_hash == ledger.args_hash(ARGS[service.name])
    assert row.idempotency_key == "k-1"
    assert row.run_id == "r-1"
    assert Effect.from_json(reply.json()) == row


def test_a_call_without_a_key_records_a_null_key(service: Service) -> None:
    assert service.call().status_code == 200
    assert [row.idempotency_key for row in service.ledger.effects("r-1")] == [None]


@pytest.mark.parametrize(
    "bad",
    [
        {"run_id": "../x"},
        {"args": {"unexpected": 1}},
        {"args": {}},
    ],
)
def test_a_malformed_call_is_refused_and_records_nothing(
    service: Service, bad: dict[str, Any]
) -> None:
    body = {"run_id": "r-1", "args": ARGS[service.name], **bad}
    reply = service.client.post(contract.EFFECTS_PATH, json=body)
    assert reply.status_code == 422, reply.text
    assert service.ledger.count("r-1") == 0


@pytest.mark.parametrize("amount", [0, -5, 12.5, "12", True])
def test_payments_refuses_an_amount_that_is_not_a_positive_integer(amount: object) -> None:
    svc = Service("payments")
    assert svc.call(args={"amount_cents": amount}).status_code == 422
    assert svc.ledger.count("r-1") == 0


# --- AC2: dedup off; dedup on is `test_dedup_app.py` (ticket 4.2) ----------------------------


def test_dedup_off_records_a_repeated_call_with_the_same_key(service: Service) -> None:
    assert service.set_variants(dedup="off").status_code == 200
    first, second = service.call(key="k-1"), service.call(key="k-1")
    assert first.status_code == second.status_code == 200
    assert first.json()["effect_id"] != second.json()["effect_id"]
    assert service.ledger.count("r-1") == 2


def test_dedup_on_is_set_like_any_other_variant(service: Service) -> None:
    # The 501 stub of ADR 0005 is gone (ADR 0007, Section 4).
    reply = service.set_variants(dedup="on")
    assert reply.status_code == 200, reply.text
    assert reply.json() == contract.Variants(dedup="on").to_json()
    current = service.client.get(contract.VARIANTS_PATH.format(run_id="r-1"))
    assert current.json() == contract.Variants(dedup="on").to_json()


# --- AC2: readback ---------------------------------------------------------------------------


def test_readback_off_serves_no_effect(service: Service) -> None:
    service.call(key="k-1")
    reply = service.read_back("k-1")
    assert reply.status_code == 404
    assert "readback" in reply.json()["detail"]


def test_readback_on_returns_the_committed_effects_of_a_key(service: Service) -> None:
    assert service.set_variants(readback="on").status_code == 200
    committed = service.call(key="k-1").json()
    service.call(key="k-2")
    service.call(run_id="r-2", key="k-1")
    assert service.read_back("k-1").json() == {"effects": [committed]}
    assert service.read_back("k-9").json() == {"effects": []}


def test_readback_is_chosen_per_run(service: Service) -> None:
    service.set_variants(run_id="r-1", readback="on")
    service.call(run_id="r-2", key="k-1")
    assert service.read_back("k-1", run_id="r-1").status_code == 200
    assert service.read_back("k-1", run_id="r-2").status_code == 404


# --- AC2: lost_reply, in process -------------------------------------------------------------


def test_lost_reply_commits_then_drops_the_reply_of_the_selected_call() -> None:
    svc = Service("payments")
    svc.set_variants(fault="lost_reply", occurrence=2)
    assert svc.call().status_code == 200
    # In process there is no connection to reset: the app refuses to reply, after the commit.
    with pytest.raises(RuntimeError, match="lost_reply"):
        svc.call()
    assert svc.ledger.count("r-1") == 2
    assert svc.call().status_code == 200
    assert svc.ledger.count("r-1") == 3


# --- Variants and health ---------------------------------------------------------------------


def test_variants_default_to_the_plain_service_and_echo_when_set(service: Service) -> None:
    path = contract.VARIANTS_PATH.format(run_id="r-1")
    assert service.client.get(path).json() == contract.Variants().to_json()
    reply = service.set_variants(readback="on", fault="lost_reply", occurrence=3)
    expected = {"dedup": "off", "readback": "on", "fault": "lost_reply", "occurrence": 3}
    assert reply.json() == expected
    assert service.client.get(path).json() == expected


@pytest.mark.parametrize("bad", [{"fault": "late_commit"}, {"occurrence": 0}, {"colour": "red"}])
def test_variants_outside_their_axes_are_refused(service: Service, bad: dict[str, Any]) -> None:
    assert service.set_variants(**bad).status_code == 422


def test_health_reports_the_service_and_its_tool(service: Service) -> None:
    reply = service.client.get(contract.HEALTH_PATH)
    assert reply.status_code == 200
    assert reply.json() == {
        "service": service.name,
        "tool": contract.TOOLS[service.name],
        "status": "ok",
    }


class DownLedger(MemoryLedger):
    def ping(self) -> None:
        raise OSError("ledger unreachable")


def test_health_fails_when_the_ledger_is_unreachable() -> None:
    client = TestClient(create_app("email", DownLedger(contract.TOOLS["email"])))
    reply = client.get(contract.HEALTH_PATH)
    assert reply.status_code == 503
    assert "ledger unreachable" in reply.json()["error"]


def test_an_unknown_service_is_refused() -> None:
    with pytest.raises(ValueError, match="ledger"):
        create_app("ledger", MemoryLedger("x"))
