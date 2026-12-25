"""The payments service (plan Section 4.2): each charge commits one row to its ledger.

`python -m eoa.services.payments` serves it over HTTP (`eoa.services.app`, ADR 0005). The
functions below write the same ledger in process, without the HTTP hop: the canonical
reproduction (`tests/integration/test_duplicate_repro.py`) binds W1's charge tool to `charge`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from eoa.services.contract import TOOLS

if TYPE_CHECKING:
    from eoa.services.postgres import PostgresLedger

SERVICE = "payments"
TOOL = TOOLS[SERVICE]


def ledger(dsn: str) -> PostgresLedger:
    """The payments ledger in the Postgres database `dsn` names."""
    # psycopg needs libpq: imported on first use, so this module loads without it.
    from eoa.services.postgres import PostgresLedger

    return PostgresLedger(dsn, SERVICE)


def ensure_ledger(dsn: str) -> None:
    """Create the ledger table and the dedup table (`payments_dedup`) when they do not exist."""
    ledger(dsn).ensure()


def charge(dsn: str, run_id: str, amount_cents: int) -> int:
    """Charge `amount_cents` for `run_id`: commit one ledger row and return its effect id.

    Every call is a new charge: without the fix nothing deduplicates a repeated call.
    """
    return ledger(dsn).record(run_id, {"amount_cents": amount_cents}, None).effect_id


def charges(dsn: str, run_id: str) -> int:
    """The number of charges the ledger holds for `run_id`."""
    return ledger(dsn).count(run_id)
