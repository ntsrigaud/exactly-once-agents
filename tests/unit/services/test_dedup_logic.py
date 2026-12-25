"""The server dedup's logic on the in-memory ledger (ticket 4.2, #14; ADR 0007, Section 4).

`eoa.services.dedup.perform` runs the steps of the ADR's transaction on whatever ledger it is
given: here `MemoryLedger`, whose `transaction` holds a lock per key and commits the ledger row
and the stored reply together, as `PostgresLedger` does on Postgres
(`tests/integration/test_dedup.py`).
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
import struct
import threading
import time
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from eoa.services import client, contract, dedup, ledger
from eoa.services.app import create_app
from eoa.services.contract import Variants
from eoa.services.ledger import Effect, LockTimeoutError, MemoryLedger, StoredReply, Transaction

SRC = Path(__file__).resolve().parents[3] / "src"
ARGS = {"amount_cents": 1250}
ON = Variants(dedup="on")
# The bound of a waiting duplicate in these tests: the logic is the same at any bound.
WAIT_S = 0.05


def book() -> MemoryLedger:
    return MemoryLedger(contract.TOOLS["payments"])


def perform(
    target: ledger.Ledger,
    key: str = "k-1",
    run_id: str = "r-1",
    args: Mapping[str, Any] = ARGS,
    variants: Variants = ON,
) -> dedup.Outcome:
    return dedup.perform(target, run_id, args, key, variants, WAIT_S)


# --- AC11: the constants and the timeout budget ----------------------------------------------


def postgres_module() -> ast.Module:
    # `eoa.services.postgres` imports psycopg, which the native runners cannot load: its
    # constants are read from its source.
    return ast.parse((SRC / "eoa" / "services" / "postgres.py").read_text(encoding="utf-8"))


def connect_timeout_s() -> float:
    values = [
        ast.literal_eval(node.value)
        for node in postgres_module().body
        if isinstance(node, ast.Assign)
        and [target.id for target in node.targets if isinstance(target, ast.Name)]
        == ["CONNECT_TIMEOUT_S"]
    ]
    assert len(values) == 1, "postgres.py assigns CONNECT_TIMEOUT_S once"
    return float(values[0])


def test_ac11_the_bound_of_a_waiting_duplicate_is_three_seconds() -> None:
    assert dedup.DEDUP_WAIT_S == 3.0
    # The service waits that long: it is the default of the app and of the logic.
    assert inspect.signature(create_app).parameters["dedup_wait_s"].default is dedup.DEDUP_WAIT_S
    assert inspect.signature(dedup.perform).parameters["wait_s"].default is dedup.DEDUP_WAIT_S


def test_ac11_the_budget_leaves_the_client_two_seconds() -> None:
    # ADR 0007, The timeout budget: CONNECT_TIMEOUT_S + DEDUP_WAIT_S + 2 <= TIMEOUT_S.
    assert connect_timeout_s() == 5
    assert client.TIMEOUT_S == 10.0
    assert connect_timeout_s() + dedup.DEDUP_WAIT_S + 2 <= client.TIMEOUT_S


def test_ac11_every_connection_to_postgres_has_the_connect_timeout() -> None:
    calls = [
        node
        for node in ast.walk(postgres_module())
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "psycopg.connect"
    ]
    assert len(calls) >= 2, "the autocommit connection and the transaction's"
    for call in calls:
        given = {word.arg: ast.unparse(word.value) for word in call.keywords}
        assert given.get("connect_timeout") == "CONNECT_TIMEOUT_S", ast.unparse(call)


# --- The table and the lock id ---------------------------------------------------------------


def test_each_service_has_a_dedup_table_with_the_columns_of_adr_0007() -> None:
    assert dict(dedup.DEDUP_TABLES) == {"payments": "payments_dedup", "email": "email_dedup"}
    assert dedup.COLUMN_TYPES == (
        ("idempotency_key", "TEXT PRIMARY KEY"),
        ("run_id", "TEXT NOT NULL"),
        ("args_hash", "TEXT NOT NULL"),
        ("effect_id", "BIGINT NOT NULL"),
        ("reply", "TEXT NOT NULL"),
        ("completed_at", "TIMESTAMPTZ NOT NULL DEFAULT now()"),
    )


def test_the_lock_id_is_the_signed_first_eight_bytes_of_the_sha256() -> None:
    digest = hashlib.sha256(b"payments_dedup:k-1").digest()
    assert dedup.lock_id("payments_dedup", "k-1") == struct.unpack(">q", digest[:8])[0]
    assert dedup.lock_id("payments_dedup", "k-1") != dedup.lock_id("email_dedup", "k-1")
    assert dedup.lock_id("payments_dedup", "k-1") != dedup.lock_id("payments_dedup", "k-2")
    # UTF-8, and a value Postgres takes as a bigint whatever the key.
    accented = hashlib.sha256("email_dedup:clé".encode()).digest()
    assert dedup.lock_id("email_dedup", "clé") == struct.unpack(">q", accented[:8])[0]
    ids = [dedup.lock_id("payments_dedup", f"k-{number}") for number in range(200)]
    assert all(-(2**63) <= value < 2**63 for value in ids)
    assert any(value < 0 for value in ids), "signed: half of the ids are negative"


def test_the_reply_is_serialised_once_as_the_json_of_the_ledger_row() -> None:
    effect = book().record("r-1", {"to": "a", "subject": "é", "body": ""}, "k-1")
    text = dedup.serialise(effect)
    assert json.loads(text) == effect.to_json()
    assert Effect.from_json(json.loads(text)) == effect
    assert text == json.dumps(
        effect.to_json(), ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )


# --- AC1: the stored reply --------------------------------------------------------------------


def test_ac1_a_first_call_commits_the_ledger_row_and_its_stored_reply() -> None:
    target = book()
    outcome = perform(target)
    rows = target.effects("r-1")
    assert len(rows) == 1
    assert outcome == dedup.Outcome(reply=dedup.serialise(rows[0]), performed=True, lost=False)
    assert target.stored("k-1") == StoredReply(
        idempotency_key="k-1",
        run_id="r-1",
        args_hash=ledger.args_hash(ARGS),
        effect_id=rows[0].effect_id,
        reply=outcome.reply,
    )
    assert rows[0].idempotency_key == "k-1"


def test_ac1_a_duplicate_gets_the_stored_reply_and_writes_nothing() -> None:
    target = book()
    first = perform(target)
    again = [perform(target) for _ in range(3)]
    assert [outcome.reply for outcome in again] == [first.reply] * 3
    assert [outcome.performed for outcome in again] == [False] * 3
    assert target.count("r-1") == 1


def test_two_keys_are_two_effects() -> None:
    target = book()
    assert perform(target, key="k-1").reply != perform(target, key="k-2").reply
    assert target.count("r-1") == 2


# --- AC5: a known key with other arguments ---------------------------------------------------


@pytest.mark.parametrize(
    "other",
    [{"args": {"amount_cents": 1251}}, {"run_id": "r-2"}],
    ids=["other arguments", "another run"],
)
def test_ac5_a_known_key_with_another_call_is_refused_and_writes_nothing(
    other: dict[str, Any],
) -> None:
    target = book()
    first = perform(target)
    stored = target.stored("k-1")
    with pytest.raises(dedup.KeyReusedError):
        perform(target, **other)
    assert target.count("r-1") == 1
    assert target.count("r-2") == 0
    assert target.stored("k-1") == stored
    # The lock went with the refused transaction: the first call's duplicate is still served.
    assert perform(target).reply == first.reply


# --- AC3: a key in flight ---------------------------------------------------------------------


def test_ac3_a_duplicate_of_a_key_in_flight_ends_at_the_bound_and_writes_nothing() -> None:
    target = book()
    with target.transaction(WAIT_S) as holder:
        holder.lock("k-1")
        started = time.monotonic()
        with pytest.raises(dedup.InFlightError):
            perform(target)
        waited = time.monotonic() - started
        # Another key does not wait.
        assert perform(target, key="k-2").performed
    assert WAIT_S <= waited < WAIT_S + 2.0
    assert target.effects("r-1", "k-1") == []
    assert target.stored("k-1") is None
    # Nothing was done for the refused call: sent again, it is performed.
    assert perform(target).performed
    assert target.count("r-1") == 2


def test_a_duplicate_that_waits_less_than_the_bound_gets_the_stored_reply() -> None:
    target = book()
    locked, release = threading.Event(), threading.Event()
    replies: list[str] = []

    def first() -> None:
        with target.transaction(5.0) as txn:
            txn.lock("k-1")
            locked.set()
            assert release.wait(5.0)
            effect = txn.record("r-1", ARGS, "k-1")
            replies.append(dedup.serialise(effect))
            txn.store(StoredReply("k-1", "r-1", effect.args_hash, effect.effect_id, replies[0]))

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(first)
        assert locked.wait(5.0)
        waiting = pool.submit(dedup.perform, target, "r-1", ARGS, "k-1", ON, 5.0)
        release.set()
        holder.result(5.0)
        outcome = waiting.result(5.0)
    assert outcome == dedup.Outcome(reply=replies[0], performed=False, lost=False)
    assert target.count("r-1") == 1


def test_ac2_concurrent_calls_of_one_key_write_one_row_and_get_one_reply() -> None:
    target = book()
    calls = 20
    for round_number in range(10):
        key = f"k-{round_number}"
        barrier = threading.Barrier(calls)

        def call(key: str = key, barrier: threading.Barrier = barrier) -> dedup.Outcome:
            barrier.wait(5.0)
            return dedup.perform(target, "r-1", ARGS, key, ON, 5.0)

        with ThreadPoolExecutor(max_workers=calls) as pool:
            futures = [pool.submit(call) for _ in range(calls)]
            outcomes = [future.result(10.0) for future in futures]
        assert len({outcome.reply for outcome in outcomes}) == 1
        assert [outcome.performed for outcome in outcomes].count(True) == 1
        assert len(target.effects("r-1", key)) == 1
    assert target.count("r-1") == 10


# --- AC7 and AC10: one transaction -----------------------------------------------------------


class InjectedError(Exception):
    pass


class FailingTransaction:
    """A transaction that fails once at `point`: before or after the stored reply is written."""

    def __init__(self, inner: Transaction, owner: FailingLedger) -> None:
        self.inner = inner
        self.owner = owner

    def lock(self, idempotency_key: str) -> None:
        self.inner.lock(idempotency_key)

    def stored(self, idempotency_key: str) -> StoredReply | None:
        return self.inner.stored(idempotency_key)

    def record(self, run_id: str, args: Mapping[str, Any], idempotency_key: str | None) -> Effect:
        return self.inner.record(run_id, args, idempotency_key)

    def store(self, reply: StoredReply) -> None:
        if self.owner.fail("between"):
            raise InjectedError("after the ledger row, before the stored reply")
        self.inner.store(reply)
        if self.owner.fail("after"):
            raise InjectedError("after both rows, before the commit")

    def count(self, run_id: str) -> int:
        return self.inner.count(run_id)


class FailingLedger(MemoryLedger):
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
        with super().transaction(lock_wait_s) as inner:
            yield FailingTransaction(inner, self)


@pytest.mark.parametrize("point", ["between", "after"])
def test_ac7_a_failure_inside_the_transaction_leaves_neither_row(point: str) -> None:
    target = FailingLedger(contract.TOOLS["payments"], point)
    with pytest.raises(InjectedError):
        perform(target)
    assert target.effects("r-1") == []
    assert target.stored("k-1") is None
    # AC10: the same call, sent again with its key, is performed once.
    outcome = perform(target)
    assert outcome.performed
    assert perform(target).reply == outcome.reply
    assert target.count("r-1") == 1
    stored = target.stored("k-1")
    assert stored is not None
    assert stored.effect_id == target.effects("r-1")[0].effect_id


def test_the_memory_transaction_commits_both_rows_or_neither() -> None:
    target = book()
    with pytest.raises(InjectedError), target.transaction(WAIT_S) as txn:
        txn.lock("k-1")
        effect = txn.record("r-1", ARGS, "k-1")
        assert txn.count("r-1") == 1, "a transaction counts its own row"
        assert target.count("r-1") == 0, "which nobody else sees before the commit"
        txn.store(StoredReply("k-1", "r-1", effect.args_hash, effect.effect_id, "{}"))
        raise InjectedError
    assert (target.count("r-1"), target.stored("k-1")) == (0, None)
    with target.transaction(WAIT_S) as txn:
        txn.lock("k-1")
        assert txn.stored("k-1") is None
        effect = txn.record("r-1", ARGS, "k-1")
        txn.store(StoredReply("k-1", "r-1", effect.args_hash, effect.effect_id, "{}"))
    assert target.effects("r-1") == [effect]
    assert target.stored("k-1") == StoredReply(
        "k-1", "r-1", effect.args_hash, effect.effect_id, "{}"
    )


def test_the_memory_transaction_refuses_a_second_stored_reply_for_a_key() -> None:
    # The primary key of the dedup table, the second guard of ADR 0007.
    target = book()
    perform(target)
    with pytest.raises(ValueError, match="k-1"), target.transaction(WAIT_S) as txn:
        effect = txn.record("r-1", ARGS, "k-1")
        txn.store(StoredReply("k-1", "r-1", effect.args_hash, effect.effect_id, "{}"))
    assert target.count("r-1") == 1


def test_the_memory_commit_refuses_a_stored_reply_written_beside_it() -> None:
    target = book()
    with pytest.raises(ValueError, match="k-1"), target.transaction(WAIT_S) as late:
        effect = late.record("r-1", ARGS, "k-1")
        late.store(StoredReply("k-1", "r-1", effect.args_hash, effect.effect_id, "{}"))
        # Another transaction commits the key before this one, which took no lock.
        perform(target)
    assert target.count("r-1") == 1
    assert target.effects("r-1")[0].effect_id != effect.effect_id


def test_a_memory_transaction_takes_the_lock_of_a_key_once() -> None:
    target = book()
    with target.transaction(WAIT_S) as txn:
        txn.lock("k-1")
        txn.lock("k-1")
    # And gives it back when it ends.
    with target.transaction(WAIT_S) as txn:
        txn.lock("k-1")


def test_the_memory_lock_wait_ends_with_a_lock_timeout() -> None:
    target = book()
    with target.transaction(WAIT_S) as holder, target.transaction(WAIT_S) as waiter:
        holder.lock("k-1")
        with pytest.raises(LockTimeoutError):
            waiter.lock("k-1")


# --- AC4: lost_reply under dedup --------------------------------------------------------------


def test_ac4_lost_reply_selects_only_a_call_that_inserted_a_row() -> None:
    target = book()
    lose_second = Variants(dedup="on", fault="lost_reply", occurrence=2)
    assert not perform(target, key="k-1", variants=lose_second).lost
    # A duplicate inserts no row and is never selected, though the run still holds one row.
    assert not perform(target, key="k-1", variants=lose_second).lost
    lost = perform(target, key="k-2", variants=lose_second)
    assert (lost.performed, lost.lost) == (True, True)
    assert target.stored("k-2") is not None, "the key is done when its reply is lost"
    # The retry of the lost call counts the same two rows, and gets the stored reply.
    retried = perform(target, key="k-2", variants=lose_second)
    assert (retried.reply, retried.performed, retried.lost) == (lost.reply, False, False)
    assert target.count("r-1") == 2
