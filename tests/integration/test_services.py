"""The payments and email services under a launcher, on Postgres (ticket 2.1, AC1 to AC3).

`make it` runs this module in the Compose stack's runner, which reaches each service by its
service name (`EOA_LAUNCHER=compose`); `allinone it` runs it beside the services that
`eoa.services.launch` started, which exports `EOA_PAYMENTS_URL` and `EOA_EMAIL_URL`. Either way
both services must be up and healthy: a missing address fails the module, it never skips.

The module skips unless `httpx` and `psycopg` are installed and `EOA_PG_DSN` names the Postgres
database that holds the services' ledgers.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from typing import Any

import pytest

HAVE_DEPS = all(importlib.util.find_spec(name) is not None for name in ("httpx", "psycopg"))

if HAVE_DEPS:
    import httpx
    import psycopg
    from psycopg import sql

    from eoa.services import contract, email, ledger, payments
    from eoa.services.client import ServiceClient
    from eoa.services.contract import Variants
    from eoa.services.ledger import Effect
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


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_DEPS:
        pytest.skip("httpx or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    return url


def run_id() -> str:
    return f"svc-{uuid.uuid4().hex[:12]}"


def client(name: str) -> ServiceClient:
    return ServiceClient(contract.service_url(name, os.environ))


def rows(dsn: str, name: str, run: str) -> list[tuple[Any, ...]]:
    """The run's rows of service `name`'s ledger table, read from Postgres directly."""
    columns = sql.SQL(", ").join(sql.Identifier(column) for column in contract.LEDGER_COLUMNS)
    query = sql.SQL("SELECT {} FROM {} WHERE run_id = %s ORDER BY effect_id").format(
        columns, sql.Identifier(contract.LEDGER_TABLES[name])
    )
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(query, (run,)).fetchall()


@pytest.mark.parametrize("name", ["payments", "email"])
def test_ac3_the_service_runs_under_the_launcher_and_is_healthy(dsn: str, name: str) -> None:
    with client(name) as service:
        assert service.health() == {"service": name, "tool": contract.TOOLS[name], "status": "ok"}


@pytest.mark.parametrize("name", ["payments", "email"])
def test_ac1_a_call_commits_exactly_one_row_with_every_column(dsn: str, name: str) -> None:
    run = run_id()
    with client(name) as service:
        effect = service.call(run, ARGS[name], key="k-1")
    stored = rows(dsn, name, run)
    assert len(stored) == 1
    assert Effect(*stored[0]) == effect
    assert effect.tool == contract.TOOLS[name]
    assert effect.args_hash == ledger.args_hash(ARGS[name])
    assert (effect.idempotency_key, effect.run_id) == ("k-1", run)


def test_ac2_lost_reply_commits_then_resets_the_connection(dsn: str) -> None:
    run = run_id()
    with client("payments") as service:
        service.set_variants(run, Variants(fault="lost_reply"))
        with pytest.raises(httpx.TransportError) as caught:
            service.call(run, ARGS["payments"])
        assert not isinstance(caught.value, httpx.TimeoutException)
        assert len(rows(dsn, "payments", run)) == 1
        service.call(run, ARGS["payments"])
    assert len(rows(dsn, "payments", run)) == 2


def test_ac2_readback_returns_the_committed_effect_of_a_key(dsn: str) -> None:
    run = run_id()
    with client("email") as service:
        service.set_variants(run, Variants(readback="on"))
        effect = service.call(run, ARGS["email"], key="k-1")
        assert service.read_back(run, "k-1") == [effect]
        assert service.read_back(run, "k-2") == []


def test_ac2_dedup_on_is_accepted_since_the_fix(dsn: str) -> None:
    # The 501 stub of ADR 0005 is gone (ADR 0007, Section 4); `test_dedup.py` tests the dedup.
    with client("payments") as service:
        assert service.set_variants(run_id(), Variants(dedup="on")) == Variants(dedup="on")


def test_the_in_process_helpers_share_the_service_ledgers(dsn: str) -> None:
    # The canonical reproduction charges in process (payments.charge, payments.charges).
    run = run_id()
    payments.ensure_ledger(dsn)
    email.ensure_ledger(dsn)
    payments.charge(dsn, run, 1250)
    email.send(dsn, run, "customer@example.test", "Payment received", "ok")
    with client("payments") as service:
        service.call(run, ARGS["payments"])
    assert payments.charges(dsn, run) == 2
    assert email.sends(dsn, run) == 1


def test_the_postgres_ledger_filters_by_key_and_creates_its_table_once(dsn: str) -> None:
    book = PostgresLedger(dsn, "email")
    book.ensure()
    book.ensure()
    run = run_id()
    keyed = book.record(run, ARGS["email"], "k-1")
    book.record(run, ARGS["email"], None)
    assert book.effects(run, "k-1") == [keyed]
    assert [effect.idempotency_key for effect in book.effects(run)] == ["k-1", None]
    assert book.count(run) == 2
    book.ping()
