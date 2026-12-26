"""The worker's crash points and resume, on Postgres and the real services (ticket 2.3).

Each test runs the worker itself, `python -m eoa.runtime.worker <run config> <attempt>`, as the
supervisor does, with W1's tools bound to the payments and email services and the Postgres
checkpointer. A worker that reaches its run's crash point kills itself with SIGKILL; the test then
reads what is durable: the ledgers, and the thread's checkpoints and saved writes.

- AC1: at T2, T4, T5 and T6, for occurrence 1 (`charge`) and 2 (`notify`), under each
  durability, the worker dies at that point and only there.
- AC2: after a crash, attempt 1 enters the thread by the worker's re-submission rule (ADR 0007,
  Section 3; ticket 4.3, AC13), which reads what the thread holds and not the durability: with
  `invoke(None, config)` when the thread holds a checkpoint, which a SIGKILL leaves under
  `async` and `sync`; by re-submitting the original input when it holds none, which a SIGKILL
  leaves under `exit`, where `invoke(None, config)` raises `EmptyInputError`. The rule's other
  case, a thread that holds a checkpoint under `exit` after a worker that ended by an error,
  is in `test_effects.py`.
- AC4: every worker the test starts is reaped (`subprocess.run`), and none is left.

`make it` runs this module in the Compose stack's runner, `allinone it` beside the services that
`eoa.services.launch` started. It skips unless `langgraph` and `psycopg` are installed and
`EOA_PG_DSN` names the Postgres database the services and the checkpointer use.
"""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

HAVE_DEPS = all(importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg"))

if HAVE_DEPS:
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from langgraph.errors import EmptyInputError

    from eoa.model.scripted import ScriptedChatModel
    from eoa.runtime import worker
    from eoa.services import contract, email, payments
    from eoa.services.contract import RunConfig
    from eoa.workloads import w1

DSN_ENV = "EOA_PG_DSN"
SRC = Path(__file__).resolve().parents[2] / "src"
WORKER_TIMEOUT_S = 60
# Where each tool node's writes go: the channel that shows they were saved.
WRITE_CHANNEL = {"charge": "charge_id", "notify": "email_id"}
NODES = {1: "charge", 2: "notify"}


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_DEPS:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    for service in contract.SERVICES:  # a missing address fails, it never skips
        contract.service_url(service, os.environ)
    from eoa.runtime.postgres import setup

    setup(url)
    payments.ensure_ledger(url)
    email.ensure_ledger(url)
    return url


def run_worker(config: RunConfig, attempt: int) -> subprocess.CompletedProcess[str]:
    path = os.environ.get("PYTHONPATH")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC)] + ([path] if path else []))}
    return subprocess.run(
        [sys.executable, "-m", "eoa.runtime.worker", json.dumps(config.to_json()), str(attempt)],
        capture_output=True,
        text=True,
        timeout=WORKER_TIMEOUT_S,
        check=False,
        env=env,
    )


def new_config(durability: str, fault: str, occurrence: int = 1) -> RunConfig:
    return RunConfig(
        run_id=f"cp-{fault}-{durability}-{uuid.uuid4().hex[:10]}",
        durability=durability,
        fault=fault,
        occurrence=occurrence,
    )


def effects(dsn: str, run_id: str) -> tuple[int, int]:
    return payments.charges(dsn, run_id), email.sends(dsn, run_id)


def checkpoint_steps(dsn: str, run_id: str) -> list[int]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT (metadata->>'step')::int FROM checkpoints"
            " WHERE thread_id = %s AND checkpoint_ns = '' ORDER BY 1",
            (run_id,),
        ).fetchall()
    return [step for (step,) in rows]


def saved_write_channels(dsn: str, run_id: str) -> set[str]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT DISTINCT channel FROM checkpoint_writes"
            " WHERE thread_id = %s AND checkpoint_ns = ''",
            (run_id,),
        ).fetchall()
    return {channel for (channel,) in rows}


def last_json(stdout: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(stdout.strip().splitlines()[-1])
    return data


def crash(dsn: str, config: RunConfig) -> dict[str, Any]:
    """Attempt 0 of `config`: it must die by SIGKILL at its crash point; return its report."""
    died = run_worker(config, 0)
    assert died.returncode == -signal.SIGKILL, (died.returncode, died.stdout, died.stderr)
    return last_json(died.stdout)


# --- AC1: each point dies there and only there ------------------------------------------------


@pytest.mark.parametrize("durability", ["exit", "async", "sync"])
@pytest.mark.parametrize("occurrence", [1, 2])
@pytest.mark.parametrize("point", ["T2", "T4", "T5", "T6"])
def test_ac1_the_worker_dies_at_its_crash_point_and_only_there(
    dsn: str, point: str, occurrence: int, durability: str
) -> None:
    config = new_config(durability, point, occurrence)
    node = NODES[occurrence]
    report = crash(dsn, config)
    assert report == {"crashpoint": point, "node": node, "occurrence": occurrence}
    # The effects of the nodes before this one, and this node's own once its call returned.
    done_calls = occurrence - 1 if point == "T2" else occurrence
    assert effects(dsn, config.run_id) == (min(done_calls, 1), max(done_calls - 1, 0))
    step = w1.PLAN_STEP + occurrence  # the super-step the tool node runs in
    steps = checkpoint_steps(dsn, config.run_id)
    written = saved_write_channels(dsn, config.run_id)
    if durability == "exit":
        assert steps == [] and written == set()  # nothing durable until the run ends (F4)
    elif point in ("T2", "T4"):
        # The checkpoint the node starts from is saved, nothing after it.
        assert steps == list(range(-1, step))
        assert WRITE_CHANNEL[node] not in written
    elif point == "T5":
        # The node's writes are saved, its super-step's checkpoint is not.
        assert steps == list(range(-1, step))
        assert WRITE_CHANNEL[node] in written
    else:
        assert steps == list(range(-1, step + 1))


@pytest.mark.parametrize("fault", ["none", "T3"])
def test_ac1_a_run_without_a_worker_fault_never_dies(dsn: str, fault: str) -> None:
    config = new_config("sync", fault)
    if fault == "T3":
        from eoa.services.client import ServiceClient

        for name, variants in config.service_variants().items():
            with ServiceClient(contract.service_url(name, os.environ)) as client:
                client.set_variants(config.run_id, variants)
    done = run_worker(config, 0)
    assert done.returncode == 0, done.stderr
    assert "crashpoint" not in done.stdout


# --- AC2: the restarted worker resumes the thread ---------------------------------------------


def holds_checkpoint(dsn: str, run_id: str) -> bool:
    """The rule's test, asked of Postgres as the supervisor asks it before a restart."""
    from eoa.runtime import supervisor

    # The supervisor's own probe, on its bounded connection.
    return supervisor.checkpoint_probe({DSN_ENV: dsn})(run_id)


@pytest.mark.parametrize("durability", ["async", "sync"])
def test_ac2_a_thread_that_holds_a_checkpoint_after_a_kill_is_resumed_with_invoke_none(
    dsn: str, durability: str
) -> None:
    config = new_config(durability, "T4")
    crash(dsn, config)
    assert checkpoint_steps(dsn, config.run_id) == [-1, 0, 1]
    # The rule: the thread holds a checkpoint, so attempt 1 calls the graph with `None`.
    assert holds_checkpoint(dsn, config.run_id)
    resumed = run_worker(config, 1)
    assert resumed.returncode == 0, resumed.stderr
    final = last_json(resumed.stdout)
    assert (final["resume"], final["done"]) == ("invoke_none", True), final
    # The resume re-ran `charge` from the step 1 checkpoint (ADR 0002, F3), then `notify`.
    assert effects(dsn, config.run_id) == (2, 1)


def test_ac2_a_thread_left_empty_by_a_kill_under_exit_gets_the_input_again(dsn: str) -> None:
    config = new_config("exit", "T4")
    crash(dsn, config)
    assert checkpoint_steps(dsn, config.run_id) == []
    # The rule: the thread holds no checkpoint, so attempt 1 submits the input again.
    assert not holds_checkpoint(dsn, config.run_id)
    # What `invoke(None, config)` would do here (ADR 0002, F4).
    model = ScriptedChatModel(script=w1.script(worker.AMOUNT_CENTS, worker.EMAIL), seed=0)
    tools = w1.Tools(charge=lambda *args: 0, notify=lambda *args: 0)
    with PostgresSaver.from_conn_string(dsn) as saver:
        graph = w1.build(model, tools).compile(checkpointer=saver)
        with pytest.raises(EmptyInputError):
            graph.invoke(None, {"configurable": {"thread_id": config.run_id}}, durability="exit")
    resubmitted = run_worker(config, 1)
    assert resubmitted.returncode == 0, resubmitted.stderr
    final = last_json(resubmitted.stdout)
    assert (final["resume"], final["done"]) == ("resubmit", True), final
    assert final["run_id"] == config.run_id
    assert effects(dsn, config.run_id) == (2, 1)


def test_ac2_a_restarted_worker_is_disarmed(dsn: str) -> None:
    # Attempt 1 crosses the run's crash point again and goes on.
    config = new_config("sync", "T2")
    crash(dsn, config)
    resumed = run_worker(config, 1)
    assert resumed.returncode == 0, resumed.stderr
    assert "crashpoint" not in resumed.stdout
    assert effects(dsn, config.run_id) == (1, 1)
