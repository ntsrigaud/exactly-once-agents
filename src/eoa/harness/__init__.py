"""The harness: runs each run of a matrix through the run protocol (plan Section 4.2, ADR 0005).

- `matrix`: `experiments/matrix.yaml`, its cells, the run ids and the shards.
- `run`: one run through the four steps of ADR 0005, Section 4, which leaves its run directory.
- `stack`: the running stack a run goes through: both tool services, the agent host, and the
  Postgres that holds the ledgers and the checkpoints.
- `shard`: one shard of a matrix, run by run, then its aggregate (`eoa.checker aggregate`).
- `python -m eoa.harness`: the command line the entrypoint's `matrix` role runs under either
  launcher.
- `bench`: the benchmark of the fix's per-call overhead, `python -m eoa.harness.bench`, the
  entrypoint's `bench` role (ticket 4c.1, #16); it runs no matrix.

No module of this package imports psycopg when it loads: `stack` imports it inside the
functions that reach Postgres, so the unit tests run on the native tier, which has no libpq
(`tests/unit/harness/test_harness_no_libpq.py`). This module and `matrix` import the standard
library and `eoa.services.contract` only.
"""

from __future__ import annotations


class HarnessError(Exception):
    """A run or a shard the harness could not carry out; its message says which and why.

    It is never a verdict: a run that ran and failed (`run_failed`) is judged like any other.
    """


class StackError(HarnessError):
    """A part of the running stack that could not be reached, or did not do what it was asked."""
