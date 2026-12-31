"""Server dedup on Postgres (ticket 4.2, #14; ADR 0007, Section 4).

Two ways to the code, both on the stack's Postgres (`EOA_PG_DSN`):

- the stack's own services, over HTTP, as `test_services.py` reaches them: the stored reply, the
  concurrent calls, the bound of a waiting duplicate, the answers and their order, and the T3
  retry. A key `in_flight` is made by this module's own session, which takes the key's advisory
  lock, computed here as ADR 0007 states it, and holds it for as long as the test needs;
- a payments service of this process (`Local`), served by uvicorn on a socket with the same
  `create_app` and a `PostgresLedger` whose transaction the test can fail once: between the two
  writes, at the commit, or by hiding the dedup row. That is the seam of AC7 and AC10: the app
  takes its ledger as an argument, so a failure is given to it from outside and no line of the
  service knows of the test.

The module skips unless the dependencies are installed and `EOA_PG_DSN` is set.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import pytest

HAVE_DEPS = all(
    importlib.util.find_spec(name) is not None
    for name in ("httpx", "psycopg", "fastapi", "uvicorn")
)

if HAVE_DEPS:
    import httpx
    import psycopg
    import uvicorn
    from fastapi.testclient import TestClient
    from psycopg import sql

    from eoa.services import contract, dedup, ledger, postgres, server
    from eoa.services.app import create_app
    from eoa.services.client import TIMEOUT_S, ServiceClient
    from eoa.services.contract import Variants
    from eoa.services.ledger import Effect, StoredReply
    from eoa.services.postgres import PostgresLedger

DSN_ENV = "EOA_PG_DSN"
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
DEDUP_COLUMNS = ("idempotency_key", "run_id", "args_hash", "effect_id", "reply")

# AC2: 20 concurrent calls of one key, in 20 rounds per service, each round with a new key: 400
# calls per service. Every call of a round is sent at once, on a connection opened before, and
# needs its own Postgres connection before it reaches the lock, so in each round calls arrive
# at the key's lock while the first still holds it. Without the lock two of them would read no
# dedup row and both insert, and the primary key would fail one with a 500: one round would
# already show it, and 20 rounds leave no room for a lucky order.
CALLS = 20
ROUNDS = 20
# The time one service's 20 rounds may take, far above what they need.
ROUNDS_BUDGET_S = 60.0
# What an answer that waits for nothing may take.
PROMPT_S = 2.0
START_TIMEOUT_S = 10.0
# #160: how often "a 500, then a request on the same client" is repeated.
REPEATS = 200


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_DEPS:
        pytest.skip("httpx, psycopg, fastapi or uvicorn is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    return url


def new_run() -> str:
    return f"dedup-{uuid.uuid4().hex[:12]}"


def new_key() -> str:
    return uuid.uuid4().hex


def http(base_url: str) -> httpx.Client:
    return httpx.Client(base_url=base_url, timeout=TIMEOUT_S)


def stack(name: str) -> httpx.Client:
    """A plain HTTP client of the stack's service `name`: the tests read the reply's bytes."""
    return http(contract.service_url(name, os.environ))


def set_variants(service: httpx.Client, run: str, variants: Variants) -> None:
    reply = service.put(contract.VARIANTS_PATH.format(run_id=run), json=variants.to_json())
    assert reply.status_code == 200, reply.text
    assert reply.json() == variants.to_json()


def post(
    service: httpx.Client, run: str, key: str | None, args: Mapping[str, Any]
) -> httpx.Response:
    headers = {contract.IDEMPOTENCY_HEADER: key} if key is not None else {}
    return service.post(
        contract.EFFECTS_PATH, json={"run_id": run, "args": dict(args)}, headers=headers
    )


def ledger_rows(dsn: str, name: str, run: str) -> list[Effect]:
    columns = sql.SQL(", ").join(sql.Identifier(column) for column in contract.LEDGER_COLUMNS)
    query = sql.SQL("SELECT {} FROM {} WHERE run_id = %s ORDER BY effect_id").format(
        columns, sql.Identifier(contract.LEDGER_TABLES[name])
    )
    with psycopg.connect(dsn, autocommit=True) as conn:
        return [Effect(*row) for row in conn.execute(query, (run,)).fetchall()]


def dedup_rows(dsn: str, name: str, key: str) -> list[StoredReply]:
    columns = sql.SQL(", ").join(sql.Identifier(column) for column in DEDUP_COLUMNS)
    query = sql.SQL("SELECT {} FROM {} WHERE idempotency_key = %s").format(
        columns, sql.Identifier(f"{name}_dedup")
    )
    with psycopg.connect(dsn, autocommit=True) as conn:
        return [StoredReply(*row) for row in conn.execute(query, (key,)).fetchall()]


def adr_lock_id(name: str, key: str) -> int:
    """The key's advisory lock id as ADR 0007 states it, computed without the service's code."""
    digest = hashlib.sha256(f"{name}_dedup:{key}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@contextmanager
def in_flight(dsn: str, name: str, key: str) -> Iterator[None]:
    """Hold the key's lock in a transaction of this session: the key is `in_flight`."""
    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s::bigint)", (adr_lock_id(name, key),))
        try:
            yield
        finally:
            conn.rollback()


# --- The table ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["payments", "email"])
def test_the_dedup_table_is_created_once_with_the_columns_of_adr_0007(dsn: str, name: str) -> None:
    book = PostgresLedger(dsn, name)
    book.ensure()
    book.ensure()
    with psycopg.connect(dsn, autocommit=True) as conn:
        columns = conn.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = %s"
            " ORDER BY ordinal_position",
            (f"{name}_dedup",),
        ).fetchall()
        primary = conn.execute(
            "SELECT a.attname FROM pg_index i"
            " JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)"
            " WHERE i.indrelid = %s::regclass AND i.indisprimary",
            (f"{name}_dedup",),
        ).fetchall()
        ledger_unique = conn.execute(
            "SELECT count(*) FROM pg_index WHERE indrelid = %s::regclass AND indisunique"
            " AND NOT indisprimary",
            (contract.LEDGER_TABLES[name],),
        ).fetchone()
    assert columns == [
        ("idempotency_key", "text", "NO"),
        ("run_id", "text", "NO"),
        ("args_hash", "text", "NO"),
        ("effect_id", "bigint", "NO"),
        ("reply", "text", "NO"),
        ("completed_at", "timestamp with time zone", "NO"),
    ]
    assert primary == [("idempotency_key",)]
    # The ledger keeps its lack of a unique constraint on the key.
    assert ledger_unique == (0,)
    assert dedup.DEDUP_TABLES[name] == f"{name}_dedup"


# --- AC1: the stored reply, byte for byte -----------------------------------------------------


@pytest.mark.parametrize("name", ["payments", "email"])
def test_ac1_a_duplicate_gets_the_stored_reply_byte_for_byte(dsn: str, name: str) -> None:
    run, key = new_run(), new_key()
    with stack(name) as service:
        set_variants(service, run, Variants(dedup="on"))
        first = post(service, run, key, ARGS[name])
        again = [post(service, run, key, ARGS[name]) for _ in range(3)]
    assert first.status_code == 200, first.text
    assert [reply.status_code for reply in again] == [200] * 3
    assert [reply.content for reply in again] == [first.content] * 3
    for reply in (first, *again):
        assert reply.headers["content-type"] == "application/json"
    rows = ledger_rows(dsn, name, run)
    assert len(rows) == 1
    assert rows[0].idempotency_key == key
    # The JSON value is the one `dedup` off replies with for the same row.
    assert Effect.from_json(first.json()) == rows[0]
    assert dedup_rows(dsn, name, key) == [
        StoredReply(key, run, ledger.args_hash(ARGS[name]), rows[0].effect_id, first.text)
    ]
    assert dedup_rows(dsn, name, key)[0].reply.encode("utf-8") == first.content


# --- AC2: concurrent calls of one key ---------------------------------------------------------


@pytest.mark.parametrize("name", ["payments", "email"])
def test_ac2_twenty_concurrent_calls_of_one_key_write_one_row(dsn: str, name: str) -> None:
    run = new_run()
    url = contract.service_url(name, os.environ)
    clients = [http(url) for _ in range(CALLS)]
    started = time.monotonic()
    try:
        set_variants(clients[0], run, Variants(dedup="on"))
        for service in clients:
            # Open the connection now, so that the calls of a round leave together.
            assert service.get(contract.HEALTH_PATH).status_code == 200
        with ThreadPoolExecutor(max_workers=CALLS) as pool:
            for _ in range(ROUNDS):
                key = new_key()
                barrier = threading.Barrier(CALLS)

                def call(
                    service: httpx.Client, key: str = key, barrier: threading.Barrier = barrier
                ) -> httpx.Response:
                    barrier.wait(TIMEOUT_S)
                    return post(service, run, key, ARGS[name])

                replies = list(pool.map(call, clients))
                assert [reply.status_code for reply in replies] == [200] * CALLS
                assert len({reply.content for reply in replies}) == 1
                stored = dedup_rows(dsn, name, key)
                assert len(stored) == 1
                assert stored[0].reply.encode("utf-8") == replies[0].content
                assert [row.idempotency_key for row in ledger_rows(dsn, name, run)].count(key) == 1
    finally:
        for service in clients:
            service.close()
    assert len(ledger_rows(dsn, name, run)) == ROUNDS
    assert time.monotonic() - started < ROUNDS_BUDGET_S


def waiting_backends(
    watch: psycopg.Connection[tuple[Any, ...]], name: str, key: str
) -> tuple[int, int]:
    """The backends that wait now: for the ledger table of `name`, and for the lock of `key`.

    Read from `pg_locks`, the lock view: a lock asked for and not granted. An advisory lock
    taken with one `bigint` shows that id's high half in `classid`, its low half in `objid`,
    and `objsubid` 1.
    """
    on_table = watch.execute(
        "SELECT count(DISTINCT pid) FROM pg_locks WHERE locktype = 'relation' AND NOT granted"
        " AND relation = %s::regclass",
        (contract.LEDGER_TABLES[name],),
    ).fetchone()
    on_key = watch.execute(
        "SELECT count(DISTINCT pid) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        " AND objsubid = 1 AND ((classid::bigint << 32) | objid::bigint) = %s::bigint",
        (adr_lock_id(name, key),),
    ).fetchone()
    assert on_table is not None and on_key is not None
    return on_table[0], on_key[0]


@pytest.mark.parametrize("name", ["payments", "email"])
def test_ac2_while_one_call_of_a_key_is_inside_every_other_one_waits_for_its_lock(
    dsn: str, name: str
) -> None:
    """That the calls of one key wait on its lock, shown by the lock view and not by a clock.

    The rounds of the test above leave no record of a wait: a call waits there for the few
    milliseconds the one before it takes, and nothing keeps that. Here the test's own session
    holds `LOCK TABLE <ledger> IN SHARE MODE`, which holds the `INSERT` of the one call that
    is inside the key's transaction for as long as the test needs. `pg_locks` then shows that
    one backend waiting for the table and each of the 19 other calls waiting for the key's
    advisory lock. The test releases the table once it has read exactly that, and every call
    is then answered with the one stored reply.

    No sleep stands for the wait and no threshold of the test bounds it: the loop ends when
    the view shows the 20 backends, or when every call was answered without it, which the
    service's own bound (`DEDUP_WAIT_S`) brings about and which fails the test.
    """
    run, key = new_run(), new_key()
    url = contract.service_url(name, os.environ)
    clients = [http(url) for _ in range(CALLS)]
    hold = sql.SQL("LOCK TABLE {} IN SHARE MODE").format(
        sql.Identifier(contract.LEDGER_TABLES[name])
    )
    wanted = (1, CALLS - 1)
    seen = (0, 0)
    try:
        set_variants(clients[0], run, Variants(dedup="on"))
        for service in clients:
            # Open the connection now, so that the calls leave together.
            assert service.get(contract.HEALTH_PATH).status_code == 200
        with (
            psycopg.connect(dsn) as holder,
            psycopg.connect(dsn, autocommit=True) as watch,
            ThreadPoolExecutor(max_workers=CALLS) as pool,
        ):
            holder.execute(hold)
            try:
                calls = [pool.submit(post, service, run, key, ARGS[name]) for service in clients]
                while seen != wanted and not all(call.done() for call in calls):
                    seen = waiting_backends(watch, name, key)
                    time.sleep(0.01)
            finally:
                # Released whatever was seen: no later test may find the ledger locked.
                holder.rollback()
            replies = [call.result(TIMEOUT_S) for call in calls]
    finally:
        for service in clients:
            service.close()
    # One call held the key's lock and waited for the table; the 19 others waited for the key.
    assert seen == wanted, f"(waiting for the table, waiting for the key's lock) was {seen}"
    assert [reply.status_code for reply in replies] == [200] * CALLS
    assert len({reply.content for reply in replies}) == 1
    stored = dedup_rows(dsn, name, key)
    assert len(stored) == 1
    assert stored[0].reply.encode("utf-8") == replies[0].content
    assert [row.idempotency_key for row in ledger_rows(dsn, name, run)] == [key]


# --- AC3: the bound of a waiting duplicate ----------------------------------------------------


@pytest.mark.parametrize("name", ["payments", "email"])
def test_ac3_a_duplicate_of_a_key_in_flight_gets_409_within_the_bound(dsn: str, name: str) -> None:
    run, key = new_run(), new_key()
    with stack(name) as service:
        set_variants(service, run, Variants(dedup="on"))
        with in_flight(dsn, name, key):
            started = time.monotonic()
            waiting = post(service, run, key, ARGS[name])
            waited = time.monotonic() - started
            # Another key does not wait for this one.
            started = time.monotonic()
            assert post(service, run, new_key(), ARGS[name]).status_code == 200
            assert time.monotonic() - started < PROMPT_S
        assert waiting.status_code == 409, waiting.text
        assert waiting.json() == {"detail": {"error": "in_flight"}}
        # `lock_timeout` bounds the wait of the advisory lock: the answer comes at the bound,
        # inside the margin the timeout budget leaves the client.
        assert dedup.DEDUP_WAIT_S <= waited < dedup.DEDUP_WAIT_S + PROMPT_S
        assert waited < TIMEOUT_S
        assert dedup_rows(dsn, name, key) == []
        assert len(ledger_rows(dsn, name, run)) == 1, "the other key's row, and no row for this"
        # A 409 says nothing was done: the same call with the same key is then performed.
        sent_again = post(service, run, key, ARGS[name])
        assert sent_again.status_code == 200, sent_again.text
    rows = ledger_rows(dsn, name, run)
    assert [row.idempotency_key for row in rows].count(key) == 1
    assert len(rows) == 2


def test_a_duplicate_that_waits_less_than_the_bound_gets_its_answer(dsn: str) -> None:
    run, key = new_run(), new_key()
    with stack("payments") as service, ThreadPoolExecutor(max_workers=1) as pool:
        set_variants(service, run, Variants(dedup="on"))
        first = post(service, run, key, ARGS["payments"])
        with in_flight(dsn, "payments", key):
            waiting = pool.submit(post, service, run, key, ARGS["payments"])
            time.sleep(0.5)
            assert not waiting.done(), "the duplicate waits for the key's lock"
        reply = waiting.result(TIMEOUT_S)
    assert reply.status_code == 200, reply.text
    assert reply.content == first.content
    assert len(ledger_rows(dsn, "payments", run)) == 1


# --- AC4: the T3 retry ------------------------------------------------------------------------


def test_ac4_the_retry_of_a_lost_reply_gets_the_stored_reply(dsn: str) -> None:
    run, key = new_run(), new_key()
    lost = Variants(dedup="on", fault="lost_reply", occurrence=1)
    with ServiceClient(contract.service_url("payments", os.environ)) as service:
        assert service.set_variants(run, lost) == lost
        with pytest.raises(httpx.TransportError) as caught:
            service.call(run, ARGS["payments"], key=key)
        assert not isinstance(caught.value, httpx.TimeoutException)
        # The connection was reset after the commit of both rows: the key is done.
        rows = ledger_rows(dsn, "payments", run)
        assert len(rows) == 1
        stored = dedup_rows(dsn, "payments", key)
        assert [row.effect_id for row in stored] == [rows[0].effect_id]
        # The retry with the key gets the stored reply; it inserted no row and is not selected.
        assert service.call(run, ARGS["payments"], key=key) == rows[0]
        assert service.call(run, ARGS["payments"], key=key) == rows[0]
    assert ledger_rows(dsn, "payments", run) == rows
    assert dedup_rows(dsn, "payments", key) == stored


def test_ac4_lost_reply_selects_the_call_that_inserted_the_occurrence_th_row(dsn: str) -> None:
    run, first_key, second_key = new_run(), new_key(), new_key()
    lost = Variants(dedup="on", fault="lost_reply", occurrence=2)
    with ServiceClient(contract.service_url("payments", os.environ)) as service:
        service.set_variants(run, lost)
        first = service.call(run, ARGS["payments"], key=first_key)
        # A duplicate inserts no row: it is answered, and is not the run's second row.
        assert service.call(run, ARGS["payments"], key=first_key) == first
        with pytest.raises(httpx.TransportError):
            service.call(run, ARGS["payments"], key=second_key)
        retried = service.call(run, ARGS["payments"], key=second_key)
    assert ledger_rows(dsn, "payments", run) == [first, retried]


# --- AC5: no key, an empty key, a known key with another call --------------------------------


@pytest.mark.parametrize("name", ["payments", "email"])
def test_ac5_a_call_without_a_key_is_refused_and_records_nothing(dsn: str, name: str) -> None:
    run = new_run()
    with stack(name) as service:
        set_variants(service, run, Variants(dedup="on"))
        for key in (None, ""):
            reply = post(service, run, key, ARGS[name])
            assert reply.status_code == 400, reply.text
            assert reply.json() == {"detail": {"error": "missing_key"}}
    assert ledger_rows(dsn, name, run) == []
    assert dedup_rows(dsn, name, "") == []


@pytest.mark.parametrize("name", ["payments", "email"])
def test_ac5_a_known_key_with_another_call_is_refused_and_writes_no_row(
    dsn: str, name: str
) -> None:
    run, other_run, key = new_run(), new_run(), new_key()
    with stack(name) as service:
        set_variants(service, run, Variants(dedup="on"))
        set_variants(service, other_run, Variants(dedup="on"))
        first = post(service, run, key, ARGS[name])
        assert first.status_code == 200, first.text
        stored = dedup_rows(dsn, name, key)
        for refused in (
            post(service, run, key, OTHER_ARGS[name]),
            post(service, other_run, key, ARGS[name]),
        ):
            assert refused.status_code == 422, refused.text
            assert refused.json() == {"detail": {"error": "key_reused"}}
        assert post(service, run, key, ARGS[name]).content == first.content
    assert len(ledger_rows(dsn, name, run)) == 1
    assert ledger_rows(dsn, name, other_run) == []
    assert dedup_rows(dsn, name, key) == stored


# --- AC6: `dedup` off ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["payments", "email"])
def test_ac6_dedup_off_records_every_call_and_stores_no_reply(dsn: str, name: str) -> None:
    run, key = new_run(), new_key()
    with ServiceClient(contract.service_url(name, os.environ)) as service:
        # The variants of a run nobody set, then `dedup` off set by name: both are v0.1.0.
        first = service.call(run, ARGS[name], key=key)
        assert service.set_variants(run, Variants(dedup="off")) == Variants()
        second = service.call(run, ARGS[name], key=key)
        unkeyed = service.call(run, ARGS[name])
    assert first.effect_id != second.effect_id
    assert ledger_rows(dsn, name, run) == [first, second, unkeyed]
    assert unkeyed.idempotency_key is None
    assert dedup_rows(dsn, name, key) == []


# --- AC9: the order of the answers ------------------------------------------------------------


@pytest.mark.parametrize("name", ["payments", "email"])
def test_ac9_the_answers_come_in_the_order_of_adr_0007(dsn: str, name: str) -> None:
    run, off_run, key = new_run(), new_run(), new_key()
    invalid = {"unexpected": 1}
    with stack(name) as service:
        set_variants(service, run, Variants(dedup="on"))
        # 422 of the arguments before 400: invalid arguments without a key, with the body that
        # `dedup` off gives the same request.
        unkeyed = post(service, run, None, invalid)
        assert unkeyed.status_code == 422, unkeyed.text
        assert isinstance(unkeyed.json()["detail"], list)
        assert post(service, off_run, None, invalid).json() == unkeyed.json()
        # 422 of the request's shape before all.
        shape = service.post(contract.EFFECTS_PATH, json={"run_id": "../x", "args": ARGS[name]})
        assert shape.status_code == 422, shape.text
        assert isinstance(shape.json()["detail"], list)
        first = post(service, run, key, ARGS[name])
        assert first.status_code == 200, first.text
        with in_flight(dsn, name, key):
            # Neither 422 of the arguments nor 400 waits for the lock.
            started = time.monotonic()
            behind = post(service, run, key, invalid)
            assert post(service, run, None, ARGS[name]).status_code == 400
            assert time.monotonic() - started < PROMPT_S
            assert (behind.status_code, behind.json()) == (422, unkeyed.json())
            # 409 before 422 `key_reused`: a duplicate with other arguments waits to the bound.
            started = time.monotonic()
            waiting = post(service, run, key, OTHER_ARGS[name])
            waited = time.monotonic() - started
        assert waiting.status_code == 409, waiting.text
        assert waiting.json() == {"detail": {"error": "in_flight"}}
        assert dedup.DEDUP_WAIT_S <= waited < dedup.DEDUP_WAIT_S + PROMPT_S
        # Once the lock is free the same call reads the row: 422 `key_reused`.
        reused = post(service, run, key, OTHER_ARGS[name])
        assert reused.status_code == 422, reused.text
        assert reused.json() == {"detail": {"error": "key_reused"}}
        # 200 last, with the stored reply.
        assert post(service, run, key, ARGS[name]).content == first.content
    # None of the refused calls wrote a row.
    assert [Effect.from_json(first.json())] == ledger_rows(dsn, name, run)
    assert ledger_rows(dsn, name, off_run) == []
    assert len(dedup_rows(dsn, name, key)) == 1


# --- AC7 and AC10: one transaction, and the 500 of a failed one -------------------------------


class InjectedError(Exception):
    pass


class FailingTransaction:
    """The transaction of a `PostgresLedger`, failed once at the point the test named."""

    def __init__(self, inner: Any, points: list[str]) -> None:
        self.inner = inner
        self.points = points

    def take(self, point: str) -> bool:
        if point in self.points:
            self.points.remove(point)
            return True
        return False

    def lock(self, idempotency_key: str) -> None:
        self.inner.lock(idempotency_key)

    def stored(self, idempotency_key: str) -> Any:
        row = self.inner.stored(idempotency_key)
        # `blind`: a first call that somehow ran beside another and did not see its row.
        return None if self.take("blind") else row

    def record(self, run_id: str, args: Mapping[str, Any], idempotency_key: str | None) -> Any:
        return self.inner.record(run_id, args, idempotency_key)

    def store(self, reply: Any) -> None:
        if self.take("between"):
            raise InjectedError("after the ledger row, before the dedup row")
        self.inner.store(reply)
        if self.take("commit"):
            # Both rows are written; the connection is gone when the commit is sent.
            self.inner.conn.close()

    def count(self, run_id: str) -> int:
        count: int = self.inner.count(run_id)
        return count


class Local:
    """A payments service of this process on the stack's Postgres, served by uvicorn."""

    def __init__(self, dsn: str) -> None:
        points: list[str] = []

        class FailingLedger(PostgresLedger):
            @contextmanager
            def transaction(self, lock_wait_s: float) -> Iterator[Any]:
                with super().transaction(lock_wait_s) as inner:
                    yield FailingTransaction(inner, points)

        self.points = points
        book = FailingLedger(dsn, "payments")
        book.ensure()
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.bind(("127.0.0.1", 0))
        port = self.socket.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.server = uvicorn.Server(server.config(create_app("payments", book), "127.0.0.1", port))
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


@pytest.fixture(scope="module")
def local(dsn: str) -> Iterator[Local]:
    running = Local(dsn)
    running.start()
    yield running
    running.stop()


def test_the_local_service_deduplicates_as_the_stack_does(dsn: str, local: Local) -> None:
    run, key = new_run(), new_key()
    with http(local.url) as service:
        set_variants(service, run, Variants(dedup="on"))
        first = post(service, run, key, ARGS["payments"])
        assert first.status_code == 200, first.text
        assert post(service, run, key, ARGS["payments"]).content == first.content
    assert len(ledger_rows(dsn, "payments", run)) == 1
    assert local.points == []


def test_the_server_closes_the_connection_after_the_500_of_an_uncaught_error(
    dsn: str, local: Local, capsys: pytest.CaptureFixture[str]
) -> None:
    """What the server does with a connection once it answered an uncaught error (#160 AC1).

    Read from a plain socket, so that no client's pool stands between the test and the
    connection. The 500 of an uncaught error does not say `Connection: close`, and the server
    then closes the connection: the read after the reply's last byte ends the stream. Nothing
    is raced: the read waits for the close. A refusal the endpoint raises itself, the 400 of a
    missing key, leaves the connection open, and the next request on it is answered.

    It stands before the other tests of a 500 so that its 500 is the first uncaught error the
    local service logs in this process: the time it prints, from the reply's last byte to the
    close, is then that of a first log, which is the one the failed job of #160 met.
    """
    run = new_run()
    with http(local.url) as service:
        set_variants(service, run, Variants(dedup="on"))
    address = local.socket.getsockname()
    with socket.create_connection(address, timeout=TIMEOUT_S) as conn:
        for _ in range(2):
            conn.sendall(effects_request(run, None, ARGS["payments"]))
            status, headers = read_reply(conn)
            assert status == 400, "a refusal of the endpoint: the connection stays open"
            assert headers.get("connection", "").lower() != "close"
    with socket.create_connection(address, timeout=TIMEOUT_S) as conn:
        local.points.append("between")
        conn.sendall(effects_request(run, new_key(), ARGS["payments"]))
        status, headers = read_reply(conn)
        assert status == 500
        assert local.points == []
        # The reply does not announce the close: a client keeps the connection for its next
        # request.
        assert headers.get("connection", "").lower() != "close"
        # The server closes it all the same: the stream ends, within the socket's timeout.
        replied = time.monotonic()
        assert conn.recv(1) == b""
        closed = time.monotonic()
    assert ledger_rows(dsn, "payments", run) == []
    # The record the PR carries: how long after the reply's last byte the close came.
    with capsys.disabled():
        print(
            f"\nafter the first 500, the close came {(closed - replied) * 1000:.2f} ms"
            " after the reply"
        )


@pytest.mark.parametrize("point", ["between", "commit"])
def test_ac7_ac10_a_failed_transaction_is_a_500_that_leaves_neither_row(
    dsn: str, local: Local, point: str
) -> None:
    run, key = new_run(), new_key()
    with http(local.url) as service:
        set_variants(service, run, Variants(dedup="on"))
        local.points.append(point)
        failed = post(service, run, key, ARGS["payments"])
    assert failed.status_code == 500, failed.text
    assert local.points == [], "the transaction reached the point and failed there"
    # Neither the effect nor its stored reply.
    assert ledger_rows(dsn, "payments", run) == []
    assert dedup_rows(dsn, "payments", key) == []
    # AC10: the same call, sent again with its key, is performed once. On a new connection
    # (The connection after a 500, below).
    with http(local.url) as service:
        again = post(service, run, key, ARGS["payments"])
        assert again.status_code == 200, again.text
        assert post(service, run, key, ARGS["payments"]).content == again.content
    rows = ledger_rows(dsn, "payments", run)
    assert [Effect.from_json(again.json())] == rows
    assert dedup_rows(dsn, "payments", key) == [
        StoredReply(key, run, rows[0].args_hash, rows[0].effect_id, again.text)
    ]


def test_ac10_the_primary_key_fails_a_second_first_call_and_its_ledger_row(
    dsn: str, local: Local
) -> None:
    run, key = new_run(), new_key()
    with http(local.url) as service:
        set_variants(service, run, Variants(dedup="on"))
        first = post(service, run, key, ARGS["payments"])
        assert first.status_code == 200, first.text
        stored = dedup_rows(dsn, "payments", key)
        local.points.append("blind")
        failed = post(service, run, key, ARGS["payments"])
    assert failed.status_code == 500, failed.text
    assert local.points == []
    # Its ledger row went with the failed dedup row.
    assert ledger_rows(dsn, "payments", run) == [Effect.from_json(first.json())]
    assert dedup_rows(dsn, "payments", key) == stored
    # On a new connection (The connection after a 500, below).
    with http(local.url) as service:
        assert post(service, run, key, ARGS["payments"]).content == first.content


def test_ac10_a_lock_wait_that_is_not_the_key_s_is_a_500_not_a_409(dsn: str, local: Local) -> None:
    run, key = new_run(), new_key()
    with http(local.url) as service:
        set_variants(service, run, Variants(dedup="on"))
        with psycopg.connect(dsn) as holder:
            # The key's lock is free; the read of the dedup row waits for the table instead.
            holder.execute("LOCK TABLE payments_dedup IN ACCESS EXCLUSIVE MODE")
            try:
                started = time.monotonic()
                failed = post(service, run, key, ARGS["payments"])
                waited = time.monotonic() - started
            finally:
                holder.rollback()
    assert failed.status_code == 500, failed.text
    # The 500 is the bound of `lock_timeout` on the table, not an error that came at once:
    # the call waited the bound out, and answered inside the client's timeout.
    assert dedup.DEDUP_WAIT_S <= waited < TIMEOUT_S, waited
    assert ledger_rows(dsn, "payments", run) == []
    assert dedup_rows(dsn, "payments", key) == []
    # On a new connection (The connection after a 500, below).
    with http(local.url) as service:
        again = post(service, run, key, ARGS["payments"])
        assert again.status_code == 200, again.text
    assert len(ledger_rows(dsn, "payments", run)) == 1


def test_ac10_a_connection_that_cannot_be_opened_is_a_500(dsn: str) -> None:
    # Nothing listens on port 1 of this host: the connect fails at once.
    unreachable = PostgresLedger("postgresql://eoa@127.0.0.1:1/eoa", "payments")
    with TestClient(create_app("payments", unreachable), raise_server_exceptions=False) as app:
        assert app.put("/runs/r-1/variants", json={"dedup": "on"}).status_code == 200
        reply = app.post(
            contract.EFFECTS_PATH,
            json={"run_id": "r-1", "args": ARGS["payments"]},
            headers={contract.IDEMPOTENCY_HEADER: new_key()},
        )
    assert reply.status_code == 500, reply.text


# --- The connection after a 500 (#160) ----------------------------------------------------------


def effects_request(run: str, key: str | None, args: Mapping[str, Any]) -> bytes:
    """The bytes of one `POST /effects` on a kept-alive HTTP/1.1 connection."""
    body = json.dumps({"run_id": run, "args": dict(args)}).encode("utf-8")
    head = [
        f"POST {contract.EFFECTS_PATH} HTTP/1.1",
        "Host: 127.0.0.1",
        "Content-Type: application/json",
        f"Content-Length: {len(body)}",
    ]
    if key is not None:
        head.append(f"{contract.IDEMPOTENCY_HEADER}: {key}")
    return ("\r\n".join(head) + "\r\n\r\n").encode("ascii") + body


def read_reply(conn: socket.socket) -> tuple[int, dict[str, str]]:
    """The status and the headers of one reply, read to the last byte of its body and no further."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(65536)
        assert chunk, f"the connection ended inside the reply's head: {data!r}"
        data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    status_line, *lines = head.decode("latin-1").split("\r\n")
    headers = {
        name.strip().lower(): value.strip()
        for name, _, value in (line.partition(":") for line in lines)
    }
    length = int(headers["content-length"])
    while len(body) < length:
        chunk = conn.recv(65536)
        assert chunk, f"the connection ended inside the reply's body: {body!r}"
        body += chunk
    assert len(body) == length, f"bytes after the reply's body: {body!r}"
    return int(status_line.split()[1]), headers


class HeldLog(logging.Handler):
    """Holds the server inside its log of an uncaught error until the test lets it go."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.reached = threading.Event()
        # Not `release`: that name is the handler's own method, which `handle` calls.
        self.let_go = threading.Event()

    def emit(self, record: logging.LogRecord) -> None:
        self.reached.set()
        self.let_go.wait(TIMEOUT_S)


def test_a_request_sent_between_a_500_and_the_server_s_close_is_reset_and_not_performed(
    dsn: str, local: Local, capsys: pytest.CaptureFixture[str]
) -> None:
    """The failure of #160, made to happen: the order is the test's, not a race's.

    The server sends the 500 of an uncaught error, then logs the error, then closes the
    connection. The test holds the server inside that log (`HeldLog`, on the logger the
    server writes the error to), and while it is held the client, which has its 500 and has
    seen no close, sends the next request on the same connection. Let go, the server closes
    a connection that holds a request it never read: the client's request ends with the
    connection error of the failed job, and the service performed nothing for it.
    """
    run, key = new_run(), new_key()
    held = HeldLog()
    log = logging.getLogger("uvicorn.error")
    log.addHandler(held)
    try:
        with http(local.url) as service, ThreadPoolExecutor(max_workers=1) as pool:
            set_variants(service, run, Variants(dedup="on"))
            local.points.append("between")
            failed = post(service, run, new_key(), ARGS["payments"])
            # The 500 is with the client before the server has logged the error.
            assert failed.status_code == 500, failed.text
            assert held.reached.wait(TIMEOUT_S), "the server logged no error after its 500"
            sent = pool.submit(post, service, run, key, ARGS["payments"])
            time.sleep(0.5)
            assert not sent.done(), "the server, held in its log, neither reads nor closes"
            held.let_go.set()
            with pytest.raises(httpx.TransportError) as caught:
                sent.result(TIMEOUT_S)
    finally:
        held.let_go.set()
        log.removeHandler(held)
    # The record the PR carries: the error as the client raised it.
    with capsys.disabled():
        print(f"\nafter a 500, a request sent before the close: {caught.value!r}")
    # One of the errors W1 retries, and not a timeout.
    assert isinstance(caught.value, httpx.NetworkError | httpx.RemoteProtocolError)
    assert not isinstance(caught.value, httpx.TimeoutException)
    # The request was never read: neither the effect nor a stored reply.
    assert ledger_rows(dsn, "payments", run) == []
    assert dedup_rows(dsn, "payments", key) == []
    # The same call, sent again with its key on a new connection, is performed once.
    with http(local.url) as service:
        again = post(service, run, key, ARGS["payments"])
        assert again.status_code == 200, again.text
    assert [row.idempotency_key for row in ledger_rows(dsn, "payments", run)] == [key]


def test_a_request_after_a_500_on_a_new_connection_is_answered_every_time(
    dsn: str, local: Local
) -> None:
    """What the tests of a 500 above do: the next request leaves on a connection of its own.

    A new client has no connection the failed request could have closed, so nothing here
    depends on when the server's close arrives. It is also what the worker does: a 500 ends
    its process (`HTTPStatusError`, which `TOOL_RETRY` does not retry), and the restarted
    worker opens its own clients.
    """
    run = new_run()
    with http(local.url) as service:
        set_variants(service, run, Variants(dedup="on"))
    for _ in range(REPEATS):
        with http(local.url) as service:
            local.points.append("between")
            failed = post(service, run, new_key(), ARGS["payments"])
        assert failed.status_code == 500, failed.text
        assert local.points == []
        with http(local.url) as service:
            again = post(service, run, new_key(), ARGS["payments"])
        assert again.status_code == 200, again.text
    assert len(ledger_rows(dsn, "payments", run)) == REPEATS


def test_a_request_after_a_500_on_the_same_client_is_answered_or_was_never_performed(
    dsn: str, local: Local, capsys: pytest.CaptureFixture[str]
) -> None:
    """The sequence that failed once in CI, repeated, with the reset taken as the worker takes it.

    A request sent on the connection of the 500 either leaves before the client has seen the
    server's close, and then meets a connection error, or leaves after it, on a connection the
    client opened anew, and is answered. Which one is a race, so neither is asserted and the
    count is printed. What is asserted is what a connection error leaves: it is one of the
    errors W1 retries (`w1.CONNECTION_ERRORS`), the service performed nothing for the request,
    and the same call sent again with its key, as `TOOL_RETRY` sends it under a fix value, is
    answered and performed once. No error is passed over: each is counted and checked.
    """
    run = new_run()
    reset_keys: list[str] = []
    errors: set[str] = set()
    with http(local.url) as service:
        set_variants(service, run, Variants(dedup="on"))
        for _ in range(REPEATS):
            local.points.append("between")
            failed = post(service, run, new_key(), ARGS["payments"])
            assert failed.status_code == 500, failed.text
            assert local.points == []
            key = new_key()
            try:
                again = post(service, run, key, ARGS["payments"])
            except httpx.TransportError as error:
                reset_keys.append(key)
                errors.add(repr(error))
                assert isinstance(error, httpx.NetworkError | httpx.RemoteProtocolError)
                assert not isinstance(error, httpx.TimeoutException)
                # The request was not performed: no ledger row and no stored reply.
                recorded = [row.idempotency_key for row in ledger_rows(dsn, "payments", run)]
                assert key not in recorded
                assert dedup_rows(dsn, "payments", key) == []
                again = post(service, run, key, ARGS["payments"])
            assert again.status_code == 200, again.text
    # The record the PR carries: printed whatever the outcome.
    with capsys.disabled():
        print(
            f"\nafter a 500, same client: {len(reset_keys)} of {REPEATS} requests met a"
            f" connection error; errors: {sorted(errors)}"
        )
    rows = [row.idempotency_key for row in ledger_rows(dsn, "payments", run)]
    assert len(rows) == REPEATS
    # One row for a key does not tell a request that was performed late, whose repeat got the
    # stored reply, from one that the server never read.
    for key in reset_keys:
        assert rows.count(key) == 1


# --- AC11: the budget, from the constants the service runs with -------------------------------


def test_ac11_the_timeout_budget_holds_for_the_constants_in_use(dsn: str) -> None:
    assert dedup.DEDUP_WAIT_S == 3.0
    assert postgres.CONNECT_TIMEOUT_S + dedup.DEDUP_WAIT_S + 2 <= TIMEOUT_S
