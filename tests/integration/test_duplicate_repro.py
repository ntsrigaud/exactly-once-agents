"""The canonical reproduction: a crash at T4 without the fix charges twice (ticket 1.3).

Plan Section 6.4: this test stays in the suite for the whole project. Today it shows the
duplicate; in Sprint 4 (ticket 4.3) it becomes the fix's acceptance test by changing
`EXPECTED_CHARGES_PER_RUN`, the one place that decides what a run must leave in the ledger.

Each run executes W1 (`eoa.workloads.w1`) on a fresh thread in a child process (this file run
as a script). W1's `charge` node calls the payments service once; the service commits one row
per charge to its ledger. The child then kills itself with SIGKILL at T4: the reply has arrived,
the node has not returned, so none of its writes are saved. A fresh child resumes the thread
with `invoke(None, config)`, as the supervisor will (plan Section 4.2), and LangGraph re-runs the
node (ADR 0002, fact F3; `test_langgraph_facts.py`), which charges again.

Durability is `async`, LangGraph's default and the mode a hosted runtime uses: it is the mode
the fix must handle, and its resume is the plain `invoke(None, config)` with no re-submission of
the input (under `exit` resume finds no checkpoint and raises `EmptyInputError`; ADR 0002). The
re-run at T4 is the same under `sync` and `exit` (ADR 0002, fact F3 and its re-run table), so
the duplicate does not hinge on the mode chosen.

The crash fires at an exact point in the node, never at random (plan Section 4.1, rule 4), so
the test is deterministic: every one of the `RUNS` runs must leave the same number of charges.

The module skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` names a Postgres
database (for example `postgresql://postgres:<pw>@127.0.0.1:55432/postgres`).
"""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

# Skip only when the packages are absent (the host gates run without them); once they are
# installed, a missing `eoa` module or a renamed API must fail the module, not skip it.
HAVE_LANGGRAPH = all(importlib.util.find_spec(name) is not None
                     for name in ("langgraph", "psycopg"))

if HAVE_LANGGRAPH:
    from langgraph.checkpoint.postgres import PostgresSaver

    from eoa.services import payments
    from eoa.workloads import w1

DSN_ENV = "EOA_PG_DSN"
SRC = Path(__file__).resolve().parents[2] / "src"
DURABILITY = "async"
RUNS = 10
AMOUNT_CENTS = 1250
CHILD_TIMEOUT_S = 30
BUDGET_S = 60.0

# The one switch between "shows the duplicate" and "the fix's acceptance test" (ticket 4.3):
# without the fix a crash at T4 leaves 2 charges per run; with it, exactly 1.
EXPECTED_CHARGES_PER_RUN = 2


# --------------------------------------------------------------------------------------------
# Child process: run W1 on one thread, crash at T4 or resume.
# --------------------------------------------------------------------------------------------


def _crash_at_t4() -> None:
    """T4: the payments reply arrived, the node has not returned."""
    sys.stdout.flush()
    os.kill(os.getpid(), signal.SIGKILL)


def child_main(argv: list[str]) -> int:
    dsn, run_id, phase = argv
    after_charge = _crash_at_t4 if phase == "run" else None
    with PostgresSaver.from_conn_string(dsn) as saver:
        graph = w1.build(dsn, after_charge=after_charge).compile(checkpointer=saver)
        config = {"configurable": {"thread_id": run_id}}
        graph_input = None if phase == "resume" else {"run_id": run_id,
                                                      "amount_cents": AMOUNT_CENTS}
        result = graph.invoke(graph_input, config, durability=DURABILITY)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(child_main(sys.argv[1:]))

import pytest  # noqa: E402  (the child process above never needs pytest)


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_LANGGRAPH:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    with PostgresSaver.from_conn_string(url) as saver:
        saver.setup()
    payments.ensure_ledger(url)
    return url


def run_phase(dsn: str, run_id: str, phase: str) -> subprocess.CompletedProcess[str]:
    path = os.environ.get("PYTHONPATH")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC)] + ([path] if path else []))}
    return subprocess.run(
        [sys.executable, __file__, dsn, run_id, phase],
        capture_output=True, text=True, timeout=CHILD_TIMEOUT_S, check=False, env=env,
    )


def crash_at_t4_then_resume(dsn: str) -> int:
    """One run of W1: crash at T4, resume the thread, return the run's charges in the ledger."""
    run_id = f"repro-{uuid.uuid4().hex[:12]}"
    run = run_phase(dsn, run_id, "run")
    assert run.returncode == -signal.SIGKILL, (run.returncode, run.stdout, run.stderr)
    # The effect was committed before the crash: this is T4, not a crash before the call.
    assert payments.charges(dsn, run_id) == 1
    resume = run_phase(dsn, run_id, "resume")
    assert resume.returncode == 0, resume.stderr
    final = json.loads(resume.stdout.strip().splitlines()[-1])
    assert final["run_id"] == run_id and final["amount_cents"] == AMOUNT_CENTS, final
    assert isinstance(final["charge_id"], int), final
    return payments.charges(dsn, run_id)


def test_crash_at_t4_charges_w1_twice_in_every_run(dsn: str) -> None:
    """Given a crash at T4 and no fix, when W1 runs `RUNS` times, each run is charged twice."""
    started = time.monotonic()
    per_run = [crash_at_t4_then_resume(dsn) for _ in range(RUNS)]
    elapsed = time.monotonic() - started
    print(f"duplicate repro: {RUNS} runs, charges per run {per_run}, {elapsed:.1f} s")
    assert per_run == [EXPECTED_CHARGES_PER_RUN] * RUNS, per_run
    assert elapsed < BUDGET_S, elapsed
