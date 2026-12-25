"""Server dedup (ADR 0007, Section 4): a keyed call is performed once, then answered again.

With `dedup` on for a run, a service performs a `POST /effects` that carries a key in one
transaction of its ledger (`perform`):

1. it takes the key's lock, waiting at most `DEDUP_WAIT_S`: past that bound the key is
   `in_flight` and the call is refused (`InFlightError`, the service's 409);
2. it reads the key's stored reply, under the lock;
3. a stored reply of the same run and arguments is the answer, and nothing is written;
4. a stored reply of another run or of other arguments refuses the call (`KeyReusedError`,
   the service's 422);
5. no stored reply: it writes the ledger row, serialises the reply once and writes it as the
   key's stored reply. The two rows commit together, or neither does.

This module holds the steps and the names; the SQL of the transaction is in
`eoa.services.postgres`, and `eoa.services.ledger.MemoryLedger` runs the same steps in memory
for the unit tests. It imports no psycopg, so it loads where libpq is absent.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, LiteralString

from eoa.services.contract import Variants
from eoa.services.ledger import Effect, Ledger, LockTimeoutError, StoredReply, args_hash

# The bound of a waiting duplicate, in seconds. With the service's connect timeout it stays 2 s
# under the client's timeout (ADR 0007, The timeout budget), so a duplicate gets its 409 before
# its own client gives up.
DEDUP_WAIT_S = 3.0

# Each service's dedup table, beside its ledger table (`contract.LEDGER_TABLES`).
DEDUP_TABLES: Mapping[str, str] = MappingProxyType(
    {"payments": "payments_dedup", "email": "email_dedup"}
)

# The table definition, column by column.
COLUMN_TYPES: tuple[tuple[str, LiteralString], ...] = (
    ("idempotency_key", "TEXT PRIMARY KEY"),
    ("run_id", "TEXT NOT NULL"),
    ("args_hash", "TEXT NOT NULL"),
    ("effect_id", "BIGINT NOT NULL"),
    # TEXT, not JSONB: a duplicate gets the first reply's bytes, which JSONB does not keep.
    ("reply", "TEXT NOT NULL"),
    ("completed_at", "TIMESTAMPTZ NOT NULL DEFAULT now()"),
)
# The columns a stored reply is read from and written to, in the order of `StoredReply`.
STORED_COLUMNS = ("idempotency_key", "run_id", "args_hash", "effect_id", "reply")


class InFlightError(Exception):
    """The key's lock was not free within the bound: a first call is still being performed."""


class KeyReusedError(Exception):
    """The key's stored reply answers another call: another run, or other arguments."""


@dataclass(frozen=True)
class Outcome:
    """What a keyed call ended as: the body of its reply, and what the call did for it.

    `performed`: the call inserted the ledger row; false for a duplicate, answered from the
    stored reply. `lost`: the `lost_reply` fault selected the call, so its reply is not sent.
    """

    reply: str
    performed: bool
    lost: bool


def lock_id(table: str, idempotency_key: str) -> int:
    """The advisory lock id of a key: the first 8 bytes of the SHA-256 of `<table>:<key>`.

    The text is hashed as UTF-8 and the bytes are read as a signed big-endian 64-bit integer,
    which is what Postgres takes. Two keys with one id only wait for each other.
    """
    digest = hashlib.sha256(f"{table}:{idempotency_key}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def serialise(effect: Effect) -> str:
    """The body of the reply for a ledger row: its JSON, serialised once and then stored."""
    return json.dumps(effect.to_json(), ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def perform(
    ledger: Ledger,
    run_id: str,
    args: Mapping[str, Any],
    idempotency_key: str,
    variants: Variants,
    wait_s: float = DEDUP_WAIT_S,
) -> Outcome:
    """Perform the keyed call once: the reply of the call, or of the first call with its key.

    `args` are the arguments the service validated. An error other than the two this module
    names is the transaction's own and is raised unchanged: nothing is then written, or, when
    the commit itself failed, both rows or neither.
    """
    hashed = args_hash(args)
    with ledger.transaction(wait_s) as transaction:
        try:
            transaction.lock(idempotency_key)
        except LockTimeoutError:
            raise InFlightError(idempotency_key) from None
        stored = transaction.stored(idempotency_key)
        if stored is not None:
            if (stored.run_id, stored.args_hash) != (run_id, hashed):
                raise KeyReusedError(idempotency_key)
            return Outcome(reply=stored.reply, performed=False, lost=False)
        effect = transaction.record(run_id, args, idempotency_key)
        reply = serialise(effect)
        transaction.store(
            StoredReply(
                idempotency_key=idempotency_key,
                run_id=run_id,
                args_hash=effect.args_hash,
                effect_id=effect.effect_id,
                reply=reply,
            )
        )
        # Counted inside the transaction, after the insert: only a call that inserted a row can
        # be the run's `occurrence`-th, so the retry of a lost call is never selected again.
        lost = variants.fault == "lost_reply" and transaction.count(run_id) == variants.occurrence
        outcome = Outcome(reply=reply, performed=True, lost=lost)
    return outcome
