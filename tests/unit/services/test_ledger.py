"""The effect ledger (ticket 2.1, AC1 and AC4): one row per effect, in the frozen schema.

`MemoryLedger` runs here, without Postgres (plan Section 4.1, rule 3); `PostgresLedger` runs the
same operations against Postgres in `tests/integration/test_services.py`.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import fields
from datetime import UTC, datetime

import pytest

from eoa.services import contract, ledger
from eoa.services.ledger import Effect, MemoryLedger


def test_an_effect_has_the_frozen_columns_in_order() -> None:
    assert tuple(f.name for f in fields(Effect)) == contract.LEDGER_COLUMNS


def test_the_table_definition_has_the_frozen_columns_in_order() -> None:
    assert tuple(name for name, _ in ledger.COLUMN_TYPES) == contract.LEDGER_COLUMNS
    assert dict(ledger.COLUMN_TYPES)["idempotency_key"] == "TEXT NULL"
    assert dict(ledger.COLUMN_TYPES)["effect_id"] == "BIGSERIAL PRIMARY KEY"


def test_args_hash_is_the_sha256_of_the_canonical_json() -> None:
    args = {"to": "a@example.test", "subject": "Hi", "body": "é"}
    canonical = '{"body":"é","subject":"Hi","to":"a@example.test"}'
    assert ledger.args_hash(args) == hashlib.sha256(canonical.encode()).hexdigest()
    assert ledger.args_hash(dict(reversed(list(args.items())))) == ledger.args_hash(args)
    assert ledger.args_hash({"amount_cents": 1}) != ledger.args_hash({"amount_cents": 2})


def test_a_record_writes_one_row_with_every_column() -> None:
    book = MemoryLedger("payments.charge")
    before = datetime.now(UTC)
    effect = book.record("r-1", {"amount_cents": 1250}, "k-1")
    assert effect == Effect(effect_id=1, tool="payments.charge",
                            args_hash=ledger.args_hash({"amount_cents": 1250}),
                            idempotency_key="k-1", run_id="r-1",
                            committed_at=effect.committed_at)
    assert before <= effect.committed_at <= datetime.now(UTC)
    assert book.effects("r-1") == [effect]


def test_the_ledger_records_every_call_even_a_repeated_one() -> None:
    book = MemoryLedger("email.send")
    first = book.record("r-1", {"to": "a"}, None)
    second = book.record("r-1", {"to": "a"}, None)
    book.record("r-2", {"to": "a"}, None)
    assert (first.effect_id, second.effect_id) == (1, 2)
    assert first.idempotency_key is None
    assert book.count("r-1") == 2
    assert book.count("r-2") == 1
    assert book.count("r-3") == 0


def test_effects_filter_by_idempotency_key() -> None:
    book = MemoryLedger("payments.charge")
    keyed = book.record("r-1", {"amount_cents": 1}, "k-1")
    book.record("r-1", {"amount_cents": 1}, "k-2")
    book.record("r-2", {"amount_cents": 1}, "k-1")
    assert book.effects("r-1", "k-1") == [keyed]
    assert book.effects("r-1", "k-9") == []


def test_an_effect_serialises_to_json_with_an_iso_timestamp() -> None:
    effect = MemoryLedger("payments.charge").record("r-1", {"amount_cents": 5}, None)
    data = effect.to_json()
    assert list(data) == list(contract.LEDGER_COLUMNS)
    assert datetime.fromisoformat(data["committed_at"]) == effect.committed_at
    assert json.loads(json.dumps(data)) == data
    assert Effect.from_json(data) == effect


def test_a_record_refuses_a_run_id_that_is_not_a_plain_name() -> None:
    with pytest.raises(ValueError, match="run_id"):
        MemoryLedger("payments.charge").record("../x", {"amount_cents": 5}, None)


def test_ping_succeeds_on_a_memory_ledger() -> None:
    MemoryLedger("payments.charge").ping()
