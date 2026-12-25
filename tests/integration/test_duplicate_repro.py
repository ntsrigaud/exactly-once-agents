"""The canonical reproduction: a crash at T4 without the fix charges twice (tickets 1.3, 2.2, 2.3).

Plan Section 6.4: this test stays in the suite for the whole project. Without the fix it shows
the duplicate, and `EXPECTED_CHARGES_PER_RUN` is the one place that decides what such a run
must leave in the ledger: two charges, as in v0.1.0. Since Sprint 4 (ticket 4.4, #146; ADR 0007)
the module is also the fix's acceptance test: the same reproduction with fix `client`,
`server` and `both` leaves one charge and one email in every run (AC1), and under `exit` a
crash at T4, T5 or T6 leaves two charges without a fix and one with each fix value, under the
key of the step's first execution (AC7). Those tests are at the end of the module; what
follows describes the reproduction without a fix, which they leave as it is.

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
from dataclasses import dataclass
from typing import Any

import pytest

# Skip only when the packages are absent (the host gates run without them); once they are
# installed, a missing `eoa` module or a renamed API must fail the module, not skip it.
HAVE_LANGGRAPH = all(
    importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg")
)

if HAVE_LANGGRAPH:
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg import sql

    from eoa.effects.intents import INTENT_TABLE
    from eoa.effects.key import logical_step_key
    from eoa.runtime.client import AgentHostClient, agent_host_url
    from eoa.services import email, payments
    from eoa.services.client import ServiceClient
    from eoa.services.contract import RunConfig, service_url
    from eoa.services.ledger import Effect
    from eoa.workloads import w1

DSN_ENV = "EOA_PG_DSN"
DURABILITY = "async"
RUNS = 10
BUDGET_S = 60.0

# The one switch between "shows the duplicate" and "the fix's acceptance test" (ticket 4.3):
# without the fix a crash at T4 leaves 2 charges per run; with it, exactly 1.
EXPECTED_CHARGES_PER_RUN = 2

# The fix values, and what a run with one of them leaves as (charges, emails), whatever the
# fault and the durability (ADR 0007, Section 5: every cell with a fix is 1/1).
FIXED = ("client", "server", "both")
EXPECTED_WITH_FIX = (1, 1)
# The v0.1.0 baseline of T4, T5 and T6 under `exit`, as (charges, emails).
EXPECTED_UNDER_EXIT_WITHOUT_FIX = (2, 1)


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


# --- with the fix (ticket 4.4, #146; ADR 0007, Section 5) -------------------------------------


def keys_of(run_id: str) -> tuple[str, str]:
    """The keys of W1's two calls: `charge` in step 2 and `notify` in step 3, each index 0."""
    return (
        logical_step_key(run_id, 2, "charge", ("__pregel_pull", "charge"), 0),
        logical_step_key(run_id, 3, "notify", ("__pregel_pull", "notify"), 0),
    )


def intent_keys(dsn: str, run_id: str) -> list[tuple[str, str, str]]:
    """The run's intents, in the order they were written: key, tool and state."""
    query = sql.SQL(
        "SELECT idempotency_key, tool, state FROM {} WHERE run_id = %s ORDER BY intended_at"
    ).format(sql.Identifier(INTENT_TABLE))
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(query, (run_id,)).fetchall()


@dataclass(frozen=True)
class FixedRun:
    """What one run with a crash left: its ledgers' rows, its intents and its final state."""

    run_id: str
    charges: list[Effect]
    sends: list[Effect]
    intents: list[tuple[str, str, str]]
    final: dict[str, Any]


def crash_then_restart(
    dsn: str, client: AgentHostClient, fix: str, durability: str, fault: str, resume: str
) -> FixedRun:
    """One run of W1 on the agent host with fix `fix`: a crash at `fault`, then the restart.

    The harness's part of the run protocol comes first: each service gets the variants of the
    run's fix value (`RunConfig.service_variants`). The run's events must show the path of
    the cell without a fix: one crash at `fault` in `charge`, by SIGKILL, one restart that
    enters the thread by `resume`, and the run's completion. The fix removes the duplicate,
    not the crash.
    """
    run_id = f"repro-{fix}-{fault}-{uuid.uuid4().hex[:12]}"
    config = RunConfig(run_id=run_id, durability=durability, fault=fault, fix=fix)
    for name, variants in config.service_variants().items():
        with ServiceClient(service_url(name, os.environ)) as service:
            assert service.set_variants(run_id, variants) == variants
    reply = client.run(config)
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
    assert (crash["signal"], crash["point"], crash["node"]) == ("SIGKILL", fault, "charge"), crash
    assert restart["resume"] == resume, restart
    final = final_state(dsn, run_id)
    assert final["run_id"] == run_id and final["done"] is True, final
    return FixedRun(
        run_id,
        payments.ledger(dsn).effects(run_id),
        email.ledger(dsn).effects(run_id),
        intent_keys(dsn, run_id),
        final,
    )


def one_effect_per_key(run: FixedRun, fix: str) -> None:
    """One charge and one email, each under the key of its step's first execution.

    The step executed again computed that key. Under `server`, a second execution with
    another key would have been performed, a second row. Under `client` and `both`, it would
    have written a second intent for the tool and sent a second call. The state holds the
    ids of the two rows: the second execution got the first call's reply, not a new row's.
    """
    charge_key, notify_key = keys_of(run.run_id)
    assert [effect.idempotency_key for effect in run.charges] == [charge_key], run
    assert [effect.idempotency_key for effect in run.sends] == [notify_key], run
    assert run.final["charge_id"] == run.charges[0].effect_id, run
    assert run.final["email_id"] == run.sends[0].effect_id, run
    logged = [
        (charge_key, payments.TOOL, "committed"),
        (notify_key, email.TOOL, "committed"),
    ]
    assert run.intents == (logged if fix in ("client", "both") else []), run


@pytest.mark.parametrize("fix", FIXED)
def test_ac1_with_a_fix_a_crash_at_t4_leaves_one_charge_and_one_email_in_every_run(
    dsn: str, agent_host: str, capsys: pytest.CaptureFixture[str], fix: str
) -> None:
    """The reproduction above, with fix `client`, `server` and `both`: no duplicate."""
    started = time.monotonic()
    with AgentHostClient(agent_host) as client:
        runs = [
            crash_then_restart(dsn, client, fix, DURABILITY, "T4", "invoke_none")
            for _ in range(RUNS)
        ]
    elapsed = time.monotonic() - started
    per_run = [(len(run.charges), len(run.sends)) for run in runs]
    with capsys.disabled():
        print(f"\nrepro with fix {fix}: {RUNS} runs, charges/emails {per_run}, {elapsed:.1f} s")
    assert per_run == [EXPECTED_WITH_FIX] * RUNS, per_run
    for run in runs:
        one_effect_per_key(run, fix)
    assert elapsed < BUDGET_S, elapsed


@pytest.mark.parametrize("fault", ["T4", "T5", "T6"])
def test_ac7_under_exit_a_fix_leaves_one_charge_where_none_leaves_two(
    dsn: str, agent_host: str, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    """Under `exit`, T4, T5 and T6 charge twice without a fix, and once with each fix value.

    Nothing is saved before the kill (ADR 0002, F4), so the restarted worker submits the
    input again and the graph runs again from `plan`. The nine fix cells of ADR 0007's table
    rest on `charge` computing the key of its first execution in that second run.
    """
    with AgentHostClient(agent_host) as client:
        runs = {
            fix: crash_then_restart(dsn, client, fix, "exit", fault, "resubmit")
            for fix in ("none", *FIXED)
        }
    counts = {fix: (len(run.charges), len(run.sends)) for fix, run in runs.items()}
    with capsys.disabled():
        print(f"\nexit/{fault}: charges/emails per fix value {counts}")
    # The baseline, asserted beside the fix: two charges, neither with a key, and no intent.
    baseline = runs["none"]
    assert counts["none"] == EXPECTED_UNDER_EXIT_WITHOUT_FIX, counts
    assert [effect.idempotency_key for effect in baseline.charges] == [None, None]
    assert baseline.intents == []
    for fix in FIXED:
        assert counts[fix] == EXPECTED_WITH_FIX, counts
        one_effect_per_key(runs[fix], fix)
