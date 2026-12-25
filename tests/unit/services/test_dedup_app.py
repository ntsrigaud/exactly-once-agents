"""`dedup` on over HTTP, on a memory ledger (ticket 4.2, #14; ADR 0007, Section 4).

Each request goes through the app `eoa.services.app.create_app` builds, as in
`test_service_app.py`. The answers and their order are those of ADR 0007: 422 for the request's
shape, 422 for its arguments, 400 `missing_key`, 409 `in_flight`, 422 `key_reused`, 200. The
same on Postgres, with the real bound, is `tests/integration/test_dedup.py`.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from eoa.services import contract, server
from eoa.services.app import create_app
from eoa.services.client import ServiceClient
from eoa.services.contract import Variants
from eoa.services.ledger import Effect, MemoryLedger, StoredReply, Transaction

ARGS: dict[str, dict[str, Any]] = {
    "payments": {"amount_cents": 1250},
    "email": {
        "to": "customer@example.test",
        "subject": "Payment received",
        "body": "We charged 1250 cents to your card.",
    },
}
OTHER_ARGS: dict[str, dict[str, Any]] = {
    "payments": {"amount_cents": 1251},
    "email": {**ARGS["email"], "subject": "Another subject"},
}
KEY = contract.IDEMPOTENCY_HEADER
# The bound of a waiting duplicate in these tests; the service's is `dedup.DEDUP_WAIT_S`.
WAIT_S = 0.05
START_TIMEOUT_S = 10.0


class Service:
    def __init__(self, name: str, ledger: MemoryLedger | None = None) -> None:
        self.name = name
        self.ledger = ledger or MemoryLedger(contract.TOOLS[name])
        self.app = create_app(name, self.ledger, dedup_wait_s=WAIT_S)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        assert self.set_variants(dedup="on").status_code == 200

    def call(
        self, run_id: str = "r-1", key: str | None = "k-1", args: dict[str, Any] | None = None
    ) -> Any:
        headers = {KEY: key} if key is not None else {}
        return self.client.post(
            contract.EFFECTS_PATH,
            headers=headers,
            json={"run_id": run_id, "args": ARGS[self.name] if args is None else args},
        )

    def set_variants(self, run_id: str = "r-1", **variants: Any) -> Any:
        return self.client.put(contract.VARIANTS_PATH.format(run_id=run_id), json=variants)


@pytest.fixture(params=contract.SERVICES)
def service(request: pytest.FixtureRequest) -> Iterator[Service]:
    svc = Service(request.param)
    with svc.client:
        yield svc


# --- The variants route: the 501 of ADR 0005 is gone -----------------------------------------


def test_dedup_on_is_accepted_and_answered_with_the_variants_now_set(service: Service) -> None:
    reply = service.set_variants(run_id="r-9", dedup="on", readback="on")
    assert reply.status_code == 200, reply.text
    expected = Variants(dedup="on", readback="on").to_json()
    assert reply.json() == expected
    current = service.client.get(contract.VARIANTS_PATH.format(run_id="r-9"))
    assert current.json() == expected


# --- AC1: the stored reply, byte for byte ----------------------------------------------------


def test_ac1_a_duplicate_gets_the_first_reply_byte_for_byte(service: Service) -> None:
    first = service.call()
    assert first.status_code == 200, first.text
    again = [service.call() for _ in range(3)]
    assert [reply.status_code for reply in again] == [200] * 3
    assert [reply.content for reply in again] == [first.content] * 3
    for reply in (first, *again):
        assert reply.headers["content-type"] == "application/json"
    rows = service.ledger.effects("r-1")
    assert len(rows) == 1
    # The JSON value is the one `dedup` off replies with for the same row.
    assert Effect.from_json(first.json()) == rows[0]
    assert first.json() == rows[0].to_json()
    stored = service.ledger.stored("k-1")
    assert stored is not None
    assert stored.reply.encode("utf-8") == first.content
    assert (stored.run_id, stored.args_hash, stored.effect_id) == (
        "r-1",
        rows[0].args_hash,
        rows[0].effect_id,
    )


# --- AC5: no key, an empty key, a known key with another call --------------------------------


@pytest.mark.parametrize("key", [None, ""], ids=["no header", "an empty header"])
def test_ac5_a_call_without_a_key_is_refused_and_records_nothing(
    service: Service, key: str | None
) -> None:
    reply = service.call(key=key)
    assert reply.status_code == 400, reply.text
    assert reply.json() == {"detail": {"error": "missing_key"}}
    assert service.ledger.count("r-1") == 0


def test_ac5_a_known_key_with_other_arguments_is_refused(service: Service) -> None:
    first = service.call()
    stored = service.ledger.stored("k-1")
    reply = service.call(args=OTHER_ARGS[service.name])
    assert reply.status_code == 422, reply.text
    assert reply.json() == {"detail": {"error": "key_reused"}}
    assert service.ledger.count("r-1") == 1
    assert service.ledger.stored("k-1") == stored
    assert service.call().content == first.content


def test_ac5_a_known_key_of_another_run_is_refused(service: Service) -> None:
    service.call()
    assert service.set_variants(run_id="r-2", dedup="on").status_code == 200
    reply = service.call(run_id="r-2")
    assert reply.status_code == 422, reply.text
    assert reply.json() == {"detail": {"error": "key_reused"}}
    assert (service.ledger.count("r-1"), service.ledger.count("r-2")) == (1, 0)


# --- AC9: the order of the answers ------------------------------------------------------------


def test_ac9_invalid_arguments_without_a_key_get_the_422_of_the_arguments(
    service: Service,
) -> None:
    reply = service.call(key=None, args={"unexpected": 1})
    assert reply.status_code == 422, reply.text
    assert isinstance(reply.json()["detail"], list), "the list of validation errors"
    # The same answer, with the same body, as with `dedup` off and as with a key.
    assert service.call(run_id="r-off", key=None, args={"unexpected": 1}).json() == reply.json()
    assert service.call(key="k-1", args={"unexpected": 1}).json() == reply.json()
    assert service.ledger.count("r-1") == 0


def test_ac9_the_shape_of_the_request_is_answered_before_the_key(service: Service) -> None:
    for body in ({"run_id": "../x", "args": ARGS[service.name]}, {"run_id": "r-1"}):
        reply = service.client.post(contract.EFFECTS_PATH, json=body)
        assert reply.status_code == 422, reply.text
        assert isinstance(reply.json()["detail"], list)
    assert service.ledger.count("r-1") == 0


def test_ac9_invalid_arguments_behind_a_held_lock_are_answered_without_waiting(
    service: Service,
) -> None:
    with service.ledger.transaction(WAIT_S) as holder:
        holder.lock("k-1")
        reply = service.call(args={"unexpected": 1})
        assert reply.status_code == 422, reply.text
        assert isinstance(reply.json()["detail"], list)
        # 400 before 409: a call without a key takes no lock.
        assert service.call(key=None).status_code == 400


def test_ac9_a_duplicate_with_other_arguments_gets_409_at_the_bound_then_422(
    service: Service,
) -> None:
    first = service.call()
    assert first.status_code == 200, first.text
    with service.ledger.transaction(WAIT_S) as holder:
        holder.lock("k-1")
        started = time.monotonic()
        waiting = service.call(args=OTHER_ARGS[service.name])
        waited = time.monotonic() - started
    assert waiting.status_code == 409, waiting.text
    assert waiting.json() == {"detail": {"error": "in_flight"}}
    assert WAIT_S <= waited < WAIT_S + 2.0
    # Once the key's lock is free, the same call reads the row and is refused for its arguments.
    after = service.call(args=OTHER_ARGS[service.name])
    assert after.status_code == 422, after.text
    assert after.json() == {"detail": {"error": "key_reused"}}
    assert service.ledger.count("r-1") == 1
    assert service.call().content == first.content


def test_ac3_a_duplicate_of_a_key_in_flight_gets_409_and_writes_nothing(service: Service) -> None:
    with service.ledger.transaction(WAIT_S) as holder:
        holder.lock("k-1")
        reply = service.call()
    assert reply.status_code == 409, reply.text
    assert reply.json() == {"detail": {"error": "in_flight"}}
    assert service.ledger.count("r-1") == 0
    assert service.ledger.stored("k-1") is None
    # A 409 says nothing was done: the same call with the same key may be sent again.
    assert service.call().status_code == 200
    assert service.ledger.count("r-1") == 1


# --- AC6: `dedup` off is untouched ------------------------------------------------------------


class NoTransactionLedger(MemoryLedger):
    def transaction(self, lock_wait_s: float) -> AbstractContextManager[Transaction]:
        raise AssertionError("dedup off opens no transaction")


def test_ac6_dedup_off_opens_no_transaction_and_records_every_call() -> None:
    svc = Service("payments", NoTransactionLedger(contract.TOOLS["payments"]))
    # `r-1` has `dedup` on in this service; `r-off` has the default variants.
    first, second = svc.call(run_id="r-off"), svc.call(run_id="r-off")
    assert first.status_code == second.status_code == 200
    assert first.json()["effect_id"] != second.json()["effect_id"]
    assert svc.call(run_id="r-off", key=None).status_code == 200
    assert svc.call(run_id="r-off", key="").status_code == 200
    keys = [row.idempotency_key for row in svc.ledger.effects("r-off")]
    assert keys == ["k-1", "k-1", None, ""]
    assert svc.ledger.stored("k-1") is None
    # And `dedup` on does open one: the 500 of an uncaught error.
    assert svc.call(run_id="r-1").status_code == 500


def test_dedup_is_chosen_per_run(service: Service) -> None:
    assert service.set_variants(run_id="r-2", dedup="off").status_code == 200
    service.call(run_id="r-2")
    service.call(run_id="r-2")
    service.call()
    service.call()
    assert (service.ledger.count("r-1"), service.ledger.count("r-2")) == (1, 2)


# --- AC7 and AC10: a transaction that fails is a 500 and leaves nothing ----------------------


class InjectedError(Exception):
    pass


class FailingTransaction:
    def __init__(self, inner: Transaction, owner: FailingLedger) -> None:
        self.inner = inner
        self.owner = owner
        self.lock = inner.lock
        self.stored = inner.stored
        self.record = inner.record
        self.count = inner.count

    def store(self, reply: StoredReply) -> None:
        if self.owner.fail("between"):
            raise InjectedError("after the ledger row, before the stored reply")
        self.inner.store(reply)
        if self.owner.fail("after"):
            raise InjectedError("after both rows, before the commit")


class FailingLedger(MemoryLedger):
    """A memory ledger whose next transaction fails once at `point`."""

    def __init__(self, tool: str, point: str) -> None:
        super().__init__(tool)
        self.points = [point]

    def fail(self, point: str) -> bool:
        if point in self.points:
            self.points.remove(point)
            return True
        return False

    @contextmanager
    def transaction(self, lock_wait_s: float) -> Iterator[Transaction]:
        if self.fail("connect"):
            raise InjectedError("the connection could not be opened")
        with super().transaction(lock_wait_s) as inner:
            yield FailingTransaction(inner, self)


@pytest.mark.parametrize("point", ["connect", "between", "after"])
def test_ac10_a_failed_transaction_is_a_500_and_the_call_sent_again_is_performed_once(
    point: str,
) -> None:
    svc = Service("payments", FailingLedger(contract.TOOLS["payments"], point))
    failed = svc.call()
    assert failed.status_code == 500, failed.text
    assert svc.ledger.effects("r-1") == []
    assert svc.ledger.stored("k-1") is None
    again = svc.call()
    assert again.status_code == 200, again.text
    assert svc.call().content == again.content
    assert svc.ledger.count("r-1") == 1
    assert svc.ledger.stored("k-1") is not None


# --- AC4: lost_reply under dedup --------------------------------------------------------------


def test_ac4_in_process_the_lost_call_is_committed_and_its_retry_gets_the_stored_reply() -> None:
    svc = Service("payments")
    svc.client = TestClient(svc.app)
    svc.set_variants(dedup="on", fault="lost_reply", occurrence=1)
    # In process there is no connection to reset: the app refuses to reply, after the commit.
    with pytest.raises(RuntimeError, match="lost_reply"):
        svc.call()
    rows = svc.ledger.effects("r-1")
    assert len(rows) == 1
    retried = svc.call()
    assert retried.status_code == 200, retried.text
    assert Effect.from_json(retried.json()) == rows[0]
    assert svc.ledger.count("r-1") == 1


class Running:
    """A service served by uvicorn in a thread of this process, as in `test_lost_reply.py`."""

    def __init__(self, name: str) -> None:
        self.ledger = MemoryLedger(contract.TOOLS[name])
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.bind(("127.0.0.1", 0))
        port = self.socket.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.server = uvicorn.Server(
            server.config(create_app(name, self.ledger), "127.0.0.1", port)
        )
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [self.socket]}, daemon=True
        )

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + START_TIMEOUT_S
        while not self.server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert self.server.started, "uvicorn did not start"

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=START_TIMEOUT_S)
        self.socket.close()
        assert not self.thread.is_alive(), "uvicorn did not stop"


@pytest.fixture
def payments() -> Iterator[Running]:
    running = Running("payments")
    running.start()
    yield running
    running.stop()


def test_ac4_over_a_socket_the_retry_of_a_lost_reply_gets_the_stored_reply(
    payments: Running,
) -> None:
    lost = Variants(dedup="on", fault="lost_reply", occurrence=1)
    with ServiceClient(payments.url) as client:
        assert client.set_variants("r-1", lost) == lost
        with pytest.raises(httpx.TransportError) as caught:
            client.call("r-1", ARGS["payments"], key="k-1")
        assert isinstance(caught.value, httpx.NetworkError | httpx.RemoteProtocolError)
        # The effect and its stored reply were committed before the connection was lost.
        rows = payments.ledger.effects("r-1")
        assert len(rows) == 1
        assert payments.ledger.stored("k-1") is not None
        # The retry carries the same key: it gets the stored reply, and no second row.
        assert client.call("r-1", ARGS["payments"], key="k-1") == rows[0]
        assert client.call("r-1", ARGS["payments"], key="k-1") == rows[0]
    assert payments.ledger.count("r-1") == 1
