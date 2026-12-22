"""The canonical reproduction: a crash at T4 without the fix charges twice (tickets 1.3, 2.2, 2.3).

Plan Section 6.4: this test stays in the suite for the whole project. Today it shows the
duplicate; in Sprint 4 (ticket 4.3) it becomes the fix's acceptance test by changing
`EXPECTED_CHARGES_PER_RUN`, the one place that decides what a run must leave in the ledger.

Each run is one run request to the agent host (ticket 2.3): `RunConfig(fault="T4")` under
`async` durability, on a fresh thread. The agent host's supervisor starts the worker, which runs
W1 (`plan` -> `charge` -> `notify` -> `done`, driven by the scripted model) with its tools bound
to the payments and email services. The worker dies by SIGKILL at the runtime's crash point
`crashpoint("T4")` in `charge`: the payments reply has arrived, the node has not returned, so none
of its writes are saved. The supervisor reaps it and starts a new worker, which resumes the
thread with `invoke(None, config)` (plan Section 4.2), and LangGraph re-runs the node (ADR 0002,
fact F3), which charges again, then runs `notify` and `done`.

Durability is `async`, LangGraph's default and the mode a hosted runtime uses: it is the mode
the fix must handle, and its resume is the plain `invoke(None, config)` with no re-submission of
the input. The re-run at T4 is the same under `sync` and `exit` (ADR 0002, F3 and its re-run
table; `test_w1_faults.py` runs all three), so the duplicate does not hinge on the mode chosen.

Under `async` the checkpoint `charge` starts from (step 1, saved after `plan`) is saved in the
background while `charge` runs. The runtime's T4 crash point waits until it is saved before it
kills the worker (`eoa.runtime.crashpoints`; `tests/unit/runtime/test_runtime_crashpoints.py`
forces the lagging save and shows the wait), so every run takes the same path: crash with one
charge and no email, then a resume from that checkpoint that re-runs only `charge` and sends the
one email. Each run's `events.jsonl` shows that path: one crash at T4 in `charge`, one restart
that resumes with `invoke(None, config)`, and the run's completion.

The module skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` names the
Postgres database of the services and the checkpointer; a missing agent host address fails it.
"""

from __future__ import annotations

import importlib.util
import json
import os
import time
import uuid
from typing import Any

import pytest

# Skip only when the packages are absent (the host gates run without them); once they are
# installed, a missing `eoa` module or a renamed API must fail the module, not skip it.
HAVE_LANGGRAPH = all(
    importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg")
)

if HAVE_LANGGRAPH:
    from langgraph.checkpoint.postgres import PostgresSaver

    from eoa.runtime.client import AgentHostClient, agent_host_url
    from eoa.services import email, payments
    from eoa.services.contract import RunConfig
    from eoa.workloads import w1

DSN_ENV = "EOA_PG_DSN"
DURABILITY = "async"
RUNS = 10
BUDGET_S = 60.0

# The one switch between "shows the duplicate" and "the fix's acceptance test" (ticket 4.3):
# without the fix a crash at T4 leaves 2 charges per run; with it, exactly 1.
EXPECTED_CHARGES_PER_RUN = 2


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_LANGGRAPH:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    return url


@pytest.fixture(scope="module")
def agent_host(dsn: str) -> str:
    return agent_host_url(os.environ)


def final_state(dsn: str, run_id: str) -> dict[str, Any]:
    """The channel values of the thread's last checkpoint."""
    with PostgresSaver.from_conn_string(dsn) as saver:
        saved = saver.get_tuple({"configurable": {"thread_id": run_id}})
    assert saved is not None, run_id
    return dict(saved.checkpoint["channel_values"])


def crash_at_t4_then_resume(dsn: str, client: AgentHostClient) -> int:
    """One run of W1 on the agent host: crash at T4, resume; return the run's charges."""
    run_id = f"repro-{uuid.uuid4().hex[:12]}"
    reply = client.run(RunConfig(run_id=run_id, durability=DURABILITY, fault="T4"))
    assert reply == {"run_id": run_id, "status": "run_complete", "restarts": 1}, reply
    events = [json.loads(line) for line in client.events(run_id).splitlines()]
    assert [event["event"] for event in events] == [
        "run_start",
        "worker_start",
        "crash",
        "restart",
        "worker_start",
        "run_complete",
    ], events
    crash, restart = events[2], events[3]
    # The worker died at T4 of `charge`, by SIGKILL; the new one resumed with invoke(None).
    assert (crash["signal"], crash["point"], crash["node"]) == ("SIGKILL", "T4", "charge"), crash
    assert restart["resume"] == "invoke_none", restart
    final = final_state(dsn, run_id)
    assert final["run_id"] == run_id and final["done"] is True, final
    # `notify` ran after the crash only: the one email the run expects.
    assert email.sends(dsn, run_id) == 1
    return payments.charges(dsn, run_id)


def test_w1_effects_are_the_ledger_tools_of_the_services(dsn: str) -> None:
    """W1's effects name the ledger tools of the services it is bound to here.

    The pins live in this tier, which has libpq: the unit tier imports no `psycopg`.
    """
    assert w1.CHARGE_EFFECT == payments.TOOL
    assert w1.EMAIL_EFFECT == email.TOOL
    assert w1.EXPECTED_EFFECTS == {payments.TOOL: 1, email.TOOL: 1}


def test_crash_at_t4_charges_w1_twice_in_every_run(dsn: str, agent_host: str) -> None:
    """Given a crash at T4 and no fix, when W1 runs `RUNS` times, each run is charged twice."""
    started = time.monotonic()
    with AgentHostClient(agent_host) as client:
        per_run = [crash_at_t4_then_resume(dsn, client) for _ in range(RUNS)]
    elapsed = time.monotonic() - started
    print(f"duplicate repro: {RUNS} runs, charges per run {per_run}, {elapsed:.1f} s")
    assert per_run == [EXPECTED_CHARGES_PER_RUN] * RUNS, per_run
    assert elapsed < BUDGET_S, elapsed
