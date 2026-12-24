"""The logical-step key across a real crash and resume, on Postgres (ticket 4.1, AC3 and AC4).

The crashes are those of `test_langgraph_facts.py` (ADR 0002): its graph `START -> {a, b} -> c`,
its `SpikeSaver`, its SIGKILL and its crash points, none of them copied here. This file is the
child process instead of that one: it replaces the facts module's `_record`, which every node
calls first, by one that computes the key inside the node from the node's own config
(`eoa.effects.key.key_from_config`), stores it in `eoa_spike_obs` under the node `key:<node>`,
and then records as before. The facts module's `child_main` then runs the phase unchanged.

Crash points used here (the docstring of `test_langgraph_facts.py` defines them):

- `gap`: a T4 in `a` under `async` while the checkpoint its super-step starts from is not yet
  saved, so the task id changes on resume (ADR 0002, N1). It is AC3's case.
- `t4`: a T4 in `a`, which resume re-runs.
- `t5`: `a`'s writes are saved, its sibling `b` dies; resume re-runs `b` and reuses `a`'s writes.

The module skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` names a Postgres
database, as `test_langgraph_facts.py` does.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import test_langgraph_facts as facts

from eoa.effects.key import DIGEST_SIZE, key_from_config, logical_step_key

HAVE_DEPS = facts.HAVE_LANGGRAPH

if HAVE_DEPS:
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver

SRC = Path(__file__).resolve().parents[2] / "src"
# The node name a key row is stored under: apart from the facts module's own rows, which count
# the runs of `a`, `b` and `c`.
KEY_ROW = "key:"
# The call indexes each execution computes a key for: the decorator of ticket 4.3 counts them.
CALL_INDEXES = (0, 1)

# --------------------------------------------------------------------------------------------
# Child process: the facts module's child, with a `_record` that also computes the keys.
# --------------------------------------------------------------------------------------------


def task_id_key(task_id: str, call_index: int) -> str:
    """The baseline ADR 0002 compares against: a key built from the task id."""
    text = f"{task_id}|{call_index}".encode()
    return hashlib.blake2b(text, digest_size=DIGEST_SIZE).hexdigest()


def record_with_keys(dsn: str, phase: str, node: str, config: Any, runtime: Any) -> None:
    """Called inside the node: compute its keys from its config, store them, then record."""
    keys = {
        "logical": [key_from_config(config, index) for index in CALL_INDEXES],
        "task_id": [
            task_id_key(config["configurable"]["__pregel_task_id"], index)
            for index in CALL_INDEXES
        ],
    }
    thread_id = config["configurable"]["thread_id"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO eoa_spike_obs (thread_id, phase, node, data) VALUES (%s, %s, %s, %s)",
            (thread_id, phase, KEY_ROW + node, json.dumps(keys)),
        )
    RECORD(dsn, phase, node, config, runtime)


RECORD = facts._record

if __name__ == "__main__":
    facts._record = record_with_keys
    sys.exit(facts.child_main(sys.argv[1:]))

# --------------------------------------------------------------------------------------------
# Parent: pytest tests.
# --------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_DEPS:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(facts.DSN_ENV)
    if not url:
        pytest.skip(f"{facts.DSN_ENV} is not set")
    with PostgresSaver.from_conn_string(url) as saver:
        saver.setup()
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(facts.OBS_DDL)
    return url


def run_phase(
    dsn: str, thread_id: str, durability: str, scenario: str, phase: str
) -> subprocess.CompletedProcess[str]:
    """One phase in a child process that is this file, with `eoa` on its path."""
    path = os.environ.get("PYTHONPATH")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC)] + ([path] if path else []))}
    return subprocess.run(
        [sys.executable, __file__, dsn, thread_id, durability, scenario, phase],
        capture_output=True,
        text=True,
        timeout=facts.CHILD_TIMEOUT_S,
        check=False,
        env=env,
    )


@pytest.fixture
def crash_then_resume(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The facts module's crash and resume, each phase run by this file's child."""
    monkeypatch.setattr(facts, "run_phase", run_phase)
    return facts.crash_then_resume


def keys_of(dsn: str, thread_id: str, node: str) -> list[tuple[str, dict[str, list[str]]]]:
    """The keys each execution of `node` computed, in order, each with its phase."""
    return facts.observations(dsn, thread_id, KEY_ROW + node)


# --- AC3 ------------------------------------------------------------------------------------


def test_ac3_the_logical_key_survives_a_sigkill_at_t4_under_async_and_the_task_id_key_does_not(
    dsn: str, crash_then_resume: Any
) -> None:
    """Given `a` killed at T4 under `async` and resumed, its two runs compute one key."""
    outcome = crash_then_resume(dsn, "async", "gap")
    thread_id = outcome["thread_id"]
    assert outcome["runs"]["a"] == 2, outcome["runs"]
    (crashed_phase, crashed), (resumed_phase, resumed) = keys_of(dsn, thread_id, "a")
    assert (crashed_phase, resumed_phase) == ("run", "resume")
    assert crashed["logical"] == resumed["logical"]
    # The key computed inside the node is the key of the fields ADR 0002 gives for `a`.
    assert resumed["logical"] == [
        logical_step_key(thread_id, 1, "a", ("__pregel_pull", "a"), index)
        for index in CALL_INDEXES
    ]
    # The task id changed with the unsaved start checkpoint (ADR 0002, N1), and its key with it.
    before, after = facts._first_and_last(outcome["a"])
    assert before["exec_task_id"] != after["exec_task_id"]
    for index in CALL_INDEXES:
        assert crashed["task_id"][index] == task_id_key(before["exec_task_id"], index)
        assert resumed["task_id"][index] == task_id_key(after["exec_task_id"], index)
        assert crashed["task_id"][index] != resumed["task_id"][index]


# --- AC4 ------------------------------------------------------------------------------------

# The crash point -> the node the resume re-executes (ADR 0002, the re-run table and F3).
RERUN_NODE = {"t4": "a", "t5": "b"}
# Where each node runs: its super-step. `a` and `b` share one, `c` joins them in the next.
STEP_OF = {"a": 1, "b": 1, "c": 2}


@pytest.mark.parametrize("durability", ["async", "sync"])
@pytest.mark.parametrize("point", sorted(RERUN_NODE))
def test_ac4_every_re_execution_of_a_step_has_its_key_and_two_steps_have_two(
    dsn: str, crash_then_resume: Any, point: str, durability: str
) -> None:
    outcome = crash_then_resume(dsn, durability, point)
    thread_id = outcome["thread_id"]
    assert outcome["empty_input"] is False
    rerun = RERUN_NODE[point]
    executions = {node: keys_of(dsn, thread_id, node) for node in STEP_OF}
    # The re-executed node computed its keys twice, before the crash and after the resume; every
    # node computed them at least once. (A sibling killed between its two rows may hold one key
    # row more than its runs, so only the re-executed node is counted.)
    assert outcome["runs"][rerun] == 2, outcome["runs"]
    assert [phase for phase, _ in executions[rerun]] == ["run", "resume"]
    assert all(executions.values()), executions
    # The same logical-step key in every execution of a step, for each call index.
    key_of_step: dict[str, list[str]] = {}
    for node, rows in executions.items():
        expected = [
            logical_step_key(thread_id, STEP_OF[node], node, ("__pregel_pull", node), index)
            for index in CALL_INDEXES
        ]
        for phase, keys in rows:
            assert keys["logical"] == expected, (node, phase)
        key_of_step[node] = expected
    # Different keys for two different steps of the thread: `a` and `c` are in two super-steps,
    # `a` and `b` are two nodes of one, and two calls of one node differ by their index.
    assert key_of_step["a"][0] != key_of_step["c"][0]
    every_key = [key for keys in key_of_step.values() for key in keys]
    assert len(set(every_key)) == len(STEP_OF) * len(CALL_INDEXES), key_of_step
