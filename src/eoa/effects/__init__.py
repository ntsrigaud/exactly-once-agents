"""The fix (plan Section 4.4): what makes a tool call's effect happen exactly once.

- `key`: the logical-step idempotency key, derived from the fields of ADR 0002, and the reader
  of those fields from the config a LangGraph node sees.
- `effectful`: the decorator that gives each tool call its key (ADR 0007), with the call index
  it counts per node execution.

No module here imports psycopg when it loads: the native CI runners have no libpq
(`tests/unit/test_eoa_no_libpq.py` walks this package with the rest of `src/eoa`).
"""

from eoa.effects.effectful import Effectful, Switches

__all__ = ["Effectful", "Switches"]
