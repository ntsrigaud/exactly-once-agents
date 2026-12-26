"""The intent log (ADR 0007, Section 2): one row per logical step's call.

The log is the table `effect_intents`, in the Postgres database the checkpointer uses. This
module holds what does not need Postgres: the table's definition, a row (`Intent`), the store's
operations (`IntentStore`) and `MemoryIntentStore`, which holds the same rows in memory for the
unit tests. The store on Postgres is `eoa.runtime.postgres.PostgresIntents`: this module
imports no psycopg, so it loads where libpq is absent (the native CI runners).

A row has two states. `intended`: the agent decided the call and recorded it, and does not know
whether the service performed it. `committed`: the agent holds the service's reply, in
`result`. There are two transitions and no other: no row to `intended` (`intend`), and
`intended` to `committed` (`commit`). A row is never deleted and a `committed` row never
changes. `unknown` is an outcome of reconcile, never a stored state.

The log takes no lock: a thread has one worker at a time (the supervisor reaps a worker before
it starts the next), so no two workers hold one key at once.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, LiteralString, Protocol

INTENT_TABLE: LiteralString = "effect_intents"

# The table definition, column by column, as ADR 0007 (Section 2) states it.
INTENT_COLUMNS: tuple[tuple[LiteralString, LiteralString], ...] = (
    ("idempotency_key", "TEXT PRIMARY KEY"),
    ("run_id", "TEXT NOT NULL"),
    ("tool", "TEXT NOT NULL"),
    ("args_hash", "TEXT NOT NULL"),
    ("state", "TEXT NOT NULL CHECK (state IN ('intended', 'committed'))"),
    ("result", "JSONB NULL"),
    ("intended_at", "TIMESTAMPTZ NOT NULL DEFAULT now()"),
    ("committed_at", "TIMESTAMPTZ NULL"),
)
# The table's own constraint: a row holds a result exactly when it is committed.
INTENT_CHECK: LiteralString = "CHECK ((state = 'committed') = (result IS NOT NULL))"

INTENDED = "intended"
COMMITTED = "committed"
STATES = (INTENDED, COMMITTED)


@dataclass(frozen=True)
class Intent:
    """One row of the intent log, without its two timestamps, which only the table holds."""

    idempotency_key: str
    run_id: str
    tool: str
    args_hash: str
    state: str = INTENDED
    # `None` while `intended`; once `committed`, the service's reply: the committed ledger row
    # as a JSON object with the six ledger columns.
    result: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise ValueError(f"state {self.state!r} is not one of {STATES}")
        if (self.state == COMMITTED) != (self.result is not None):
            raise ValueError("an intent holds a result exactly when it is committed")


class IntentStore(Protocol):
    """The two transitions of the intent log, each committed on its own."""

    def intend(self, key: str, run_id: str, tool: str, args_hash: str) -> tuple[Intent, bool]:
        """Write the intent of the call under `key`, or find the row the key already has.

        Returns the row, and whether this call wrote it: `(the new row, True)`, or `(the row
        that was there, False)`, which is left as it was whatever the arguments.
        """
        ...

    def commit(self, key: str, result: Mapping[str, Any]) -> None:
        """Mark the `intended` row of `key` `committed`, with the service's reply.

        Raises `IntentTransitionError` when the key has no row, or one that is not `intended`.
        """
        ...


class IntentTransitionError(RuntimeError):
    """A transition the intent log does not have was asked for: the row is left as it was."""


class MemoryIntentStore:
    """An intent log held in memory, for the unit tests."""

    def __init__(self) -> None:
        self._rows: dict[str, Intent] = {}
        self._lock = threading.Lock()

    def intend(self, key: str, run_id: str, tool: str, args_hash: str) -> tuple[Intent, bool]:
        with self._lock:
            held = self._rows.get(key)
            if held is not None:
                return held, False
            row = Intent(key, run_id, tool, args_hash)
            self._rows[key] = row
            return row, True

    def commit(self, key: str, result: Mapping[str, Any]) -> None:
        with self._lock:
            held = self._rows.get(key)
            if held is None or held.state != INTENDED:
                found = "no row" if held is None else f"a {held.state} row"
                raise IntentTransitionError(
                    f"the intent of key {key} cannot be committed: the log holds {found}"
                )
            self._rows[key] = replace(held, state=COMMITTED, result=dict(result))

    def rows(self) -> list[Intent]:
        """Every row, in the order the intents were written."""
        with self._lock:
            return list(self._rows.values())

    def get(self, key: str) -> Intent | None:
        with self._lock:
            return self._rows.get(key)
