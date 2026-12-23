"""Fixtures of the runtime's unit tests: a fake worker, and the no-leftover-process check.

The fake worker is a real child process that runs no W1. `FAKE_PLAN` (in its environment)
lists one action per attempt, comma-separated; the last one repeats. `kill` reports a crash
point on stdout as `eoa.runtime.crashpoints.crash` does and sends SIGKILL to itself; `ok` exits
0; `fail` exits 3; `sleep:<s>` sleeps, then exits 0; `hang` sleeps for a minute.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterator

import pytest

from eoa.services.contract import RunConfig

FAKE_WORKER = """
import json, os, signal, sys, time
config, attempt = json.loads(sys.argv[1]), int(sys.argv[2])
plan = os.environ.get("FAKE_PLAN", "ok").split(",")
action = plan[min(attempt, len(plan) - 1)]
if action == "kill":
    print(json.dumps({"crashpoint": "T4", "node": "charge", "occurrence": 1}), flush=True)
    os.kill(os.getpid(), signal.SIGKILL)
elif action == "fail":
    sys.exit(3)
elif action == "hang":
    time.sleep(60)
elif action.startswith("sleep:"):
    time.sleep(float(action.split(":")[1]))
print(json.dumps({"run_id": config["run_id"], "attempt": attempt, "done": True}))
"""

WorkerArgv = Callable[[RunConfig, int], list[str]]


def _fake_worker_argv(config: RunConfig, attempt: int) -> list[str]:
    return [sys.executable, "-c", FAKE_WORKER, json.dumps(config.to_json()), str(attempt)]


@pytest.fixture
def fake_worker() -> WorkerArgv:
    """The command of the fake worker, in place of `supervisor.worker_argv`."""
    return _fake_worker_argv


@pytest.fixture
def plan_env() -> Callable[[str], dict[str, str]]:
    """The environment that gives the fake worker the plan `plan`."""
    return lambda plan: {**os.environ, "FAKE_PLAN": plan}


def children_left() -> bool:
    """Whether this process has a child, running or not yet reaped."""
    try:
        os.waitpid(-1, os.WNOHANG)
    except ChildProcessError:
        return False
    return True


@pytest.fixture(autouse=True)
def no_child_remains() -> Iterator[None]:
    """AC4: no process a test started remains after it, reaped."""
    assert not children_left(), "a child process was left before this test"
    yield
    assert not children_left(), "the test left a child process"
