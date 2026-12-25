"""The fix (plan Section 4.4): what makes a tool call's effect happen exactly once.

- `key`: the logical-step idempotency key, derived from the fields of ADR 0002, and the reader
  of those fields from the config a LangGraph node sees.
- `intents`: the intent log of ADR 0007, one row per logical step's call, with its two states
  and two transitions, and the in-memory store of the unit tests.
- `effectful`: the decorator that gives each tool call its key, with the call index it counts
  per node execution, that records the call in the intent log when the log is on, and that
  reconciles an intent an earlier execution left `intended`: read back by key, send again
  with the same key, or `unknown` (ADR 0007, Section 3).

`IntentMismatch` and `UnknownOutcome` are the two errors ADR 0007 names.

No module here imports psycopg when it loads: the native CI runners have no libpq
(`tests/unit/test_eoa_no_libpq.py` walks this package with the rest of `src/eoa`). The intent
store on Postgres is in `eoa.runtime.postgres`.
"""

from eoa.effects.effectful import (
    AfterIntent,
    Effectful,
    IntentMismatch,
    ReadBack,
    Switches,
    UnknownOutcome,
)
from eoa.effects.intents import Intent, IntentStore, MemoryIntentStore

__all__ = [
    "AfterIntent",
    "Effectful",
    "Intent",
    "IntentMismatch",
    "IntentStore",
    "MemoryIntentStore",
    "ReadBack",
    "Switches",
    "UnknownOutcome",
]
