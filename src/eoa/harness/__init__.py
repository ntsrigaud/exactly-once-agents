"""The harness: runs each run of a matrix through the run protocol (plan Section 4.2, ADR 0005).

- `matrix`: `experiments/matrix.yaml`, its cells, the run ids and the shards.
- `run`: one run through the four steps of ADR 0005, Section 4, which leaves its run directory.
- `stack`: the running stack a run goes through: both tool services, the agent host, and the
  Postgres that holds the ledgers and the checkpoints.
- `shard`: one shard of a matrix, run by run, then its aggregate (`eoa.checker aggregate`).
- `python -m eoa.harness`: the command line the entrypoint's `matrix` role runs under either
  launcher.

No module of this package imports psycopg when it loads: `stack` imports it inside the two
functions that read Postgres, so the unit tests run on the native tier, which has no libpq
(`tests/unit/harness/test_harness_no_libpq.py`).
"""
