"""The agent runtime (plan Section 4.2): worker, crash points, supervisor and agent host.

- `crashpoints`: the worker crash points T2, T4, T5 and T6, and where they sit in a run of W1.
- `worker`: one process running one thread of W1 against the Postgres checkpointer and the
  tool services; it dies at the run's crash point (`python -m eoa.runtime.worker`).
- `supervisor`: starts the worker, restarts it when it dies (at most 3 times), resumes the
  thread, and records every crash and restart in `events.jsonl`.
- `agent_host`: the long-running process that takes run requests (ADR 0005, the run protocol)
  and runs a supervisor and its workers for each, reaping every child before it replies.

Only `eoa.runtime.postgres` imports psycopg, which needs libpq: every other module loads on
the native CI runners, which have none (`tests/unit/runtime/test_runtime_no_libpq.py`).
"""
