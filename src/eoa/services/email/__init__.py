"""The email service (plan Section 4.2): each email sent commits one row to its ledger.

`python -m eoa.services.email` serves it over HTTP (`eoa.services.app`, ADR 0005). The
functions below write the same ledger in process, without the HTTP hop, like
`eoa.services.payments`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from eoa.services.contract import TOOLS

if TYPE_CHECKING:
    from eoa.services.postgres import PostgresLedger

SERVICE = "email"
TOOL = TOOLS[SERVICE]


def ledger(dsn: str) -> PostgresLedger:
    """The email ledger in the Postgres database `dsn` names."""
    # psycopg needs libpq: imported on first use, so this module loads without it.
    from eoa.services.postgres import PostgresLedger

    return PostgresLedger(dsn, SERVICE)


def ensure_ledger(dsn: str) -> None:
    """Create the ledger table and the dedup table (`email_dedup`) when they do not exist."""
    ledger(dsn).ensure()


def send(dsn: str, run_id: str, to: str, subject: str, body: str) -> int:
    """Email `to` for `run_id`: commit one ledger row and return its effect id."""
    args = {"to": to, "subject": subject, "body": body}
    return ledger(dsn).record(run_id, args, None).effect_id


def sends(dsn: str, run_id: str) -> int:
    """The number of emails the ledger holds for `run_id`."""
    return ledger(dsn).count(run_id)
