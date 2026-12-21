"""The payments service, minimal (ticket 1.3): each charge commits one row to its ledger.

This is the smallest service the canonical reproduction needs: a call is an effect, and the
effect is a committed ledger row. Ticket 2.1 puts it behind FastAPI, adds the contract variants
(`dedup`, `readback`, `lost_reply`, `late_commit`) and freezes the schema in ADR 0005; nothing
here is a frozen interface yet.
"""

from __future__ import annotations

import hashlib
import json

import psycopg

TOOL = "payments.charge"

LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS payments_ledger (
    effect_id BIGSERIAL PRIMARY KEY,
    tool TEXT NOT NULL,
    args_hash TEXT NOT NULL,
    idempotency_key TEXT NULL,
    run_id TEXT NOT NULL,
    committed_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def ensure_ledger(dsn: str) -> None:
    """Create the ledger table when it does not exist."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(LEDGER_DDL)


def charge(dsn: str, run_id: str, amount_cents: int) -> int:
    """Charge `amount_cents` for `run_id`: commit one ledger row and return its effect id.

    Every call is a new charge: without the fix nothing deduplicates a repeated call.
    """
    args = json.dumps({"amount_cents": amount_cents}, sort_keys=True)
    args_hash = hashlib.sha256(args.encode()).hexdigest()
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO payments_ledger (tool, args_hash, run_id) VALUES (%s, %s, %s)"
            " RETURNING effect_id",
            (TOOL, args_hash, run_id),
        ).fetchone()
    if row is None:
        raise RuntimeError("the ledger INSERT returned no effect id")
    return int(row[0])


def charges(dsn: str, run_id: str) -> int:
    """The number of charges the ledger holds for `run_id`."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(
            "SELECT count(*) FROM payments_ledger WHERE run_id = %s", (run_id,)
        ).fetchone()
    if row is None:
        raise RuntimeError("the ledger count returned no row")
    return int(row[0])
