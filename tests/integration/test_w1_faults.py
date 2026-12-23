"""W1 under every fault and durability, on the agent host (ticket 2.3, AC5 and AC6).

The sprint's exit criterion as a test. The module plays the harness's part of the run protocol
(ADR 0005, Section 4) for one run per fault (none, T2, T3 through the payments service's
`lost_reply`, T4, T5, T6) under each durability (`exit`, `async`, `sync`):

1. it creates the run directory and writes `config.json` and `versions.json`;
2. it sets each service's variants for the run (`RunConfig.service_variants`);
3. it sends the run to the agent host, waits for its reply within `RUN_BOUND_S`, and copies the
   run's `events.jsonl` from the agent host into the run directory.

The 18 runs go to the agent host a few at a time, so they also run side by side (AC3). The test
then asserts what ADR 0002 and the plan establish: T4 charges twice; T5 and T6 charge twice
under `exit`, where nothing is saved before the run ends (plan Section 3.2, RQ1 H1; #10's
amendment of 2026-12-22), and once under `async` and `sync`; T5, T6 and no fault email once,
and no fault charges once. The T2 and T3 counts are printed, not asserted: they are recorded in
the PR, not a hypothesis here.

`make it` runs this module in the Compose stack's runner, which reaches the agent host as
`http://agent-host:8003`; `allinone it` runs it beside the agent host that `docker/allinone.sh`
starts, which exports `EOA_AGENT_HOST_URL`. A missing address fails the module, it never skips.
It skips unless `langgraph` and `psycopg` are installed and `EOA_PG_DSN` is set.
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

HAVE_DEPS = all(importlib.util.find_spec(name) is not None for name in ("langgraph", "psycopg"))

if HAVE_DEPS:
    from eoa.runtime.client import AgentHostClient, agent_host_url
    from eoa.services import contract, email, payments
    from eoa.services.client import ServiceClient
    from eoa.services.contract import RunConfig

DSN_ENV = "EOA_PG_DSN"
FAULTS = ("none", "T2", "T3", "T4", "T5", "T6")
DURABILITIES = ("exit", "async", "sync")
# The bound on one run, from its request to the agent host's reply.
RUN_BOUND_S = 60.0
# How many runs the module sends to the agent host at once.
PARALLEL_RUNS = 3
IMAGE_VERSIONS = Path("/etc/eoa/versions.json")

# What ADR 0002 and plan Section 4.3 establish, as (charges, emails); None: not asserted.
ESTABLISHED: dict[tuple[str, str], tuple[int | None, int | None]] = {
    **{("none", mode): (1, 1) for mode in DURABILITIES},
    **{("T4", mode): (2, None) for mode in DURABILITIES},
    ("T5", "exit"): (2, 1),
    ("T5", "async"): (1, 1),
    ("T5", "sync"): (1, 1),
    # Under `exit` T6 fires with nothing persisted yet, like T5 (#10, amended 2026-12-22).
    ("T6", "exit"): (2, 1),
    ("T6", "async"): (1, 1),
    ("T6", "sync"): (1, 1),
}
RECORDED = ("T2", "T3")


@dataclass
class Run:
    config: RunConfig
    directory: Path
    reply: dict[str, Any]
    seconds: float
    charges: int
    emails: int
    events: list[dict[str, Any]]


@pytest.fixture(scope="module")
def dsn() -> str:
    if not HAVE_DEPS:
        pytest.skip("langgraph or psycopg is not installed")
    url = os.environ.get(DSN_ENV)
    if not url:
        pytest.skip(f"{DSN_ENV} is not set")
    return url


@pytest.fixture(scope="module")
def agent_host(dsn: str) -> str:
    return agent_host_url(os.environ)


def versions() -> dict[str, Any]:
    """The image's versions, plus the launcher and host of this run (plan Section 4.5)."""
    image = (
        json.loads(IMAGE_VERSIONS.read_text(encoding="utf-8")) if IMAGE_VERSIONS.is_file() else {}
    )
    return {
        **image,
        "launcher": os.environ.get("EOA_LAUNCHER"),
        "host": socket.gethostname(),
        "git_sha": os.environ.get("EOA_GIT_SHA"),
    }


def run_once(dsn: str, url: str, root: Path, config: RunConfig) -> Run:
    """One run through the run protocol's steps 1 to 3."""
    directory = contract.run_dir(root, config.run_id)
    directory.mkdir(parents=True)
    (directory / "config.json").write_text(json.dumps(config.to_json()), encoding="utf-8")
    (directory / "versions.json").write_text(json.dumps(versions()), encoding="utf-8")
    for name, variants in config.service_variants().items():
        with ServiceClient(contract.service_url(name, os.environ)) as service:
            service.set_variants(config.run_id, variants)
    with AgentHostClient(url, timeout_s=RUN_BOUND_S) as client:
        started = time.monotonic()
        reply = client.run(config)
        seconds = time.monotonic() - started
        text = client.events(config.run_id)
    (directory / "events.jsonl").write_text(text, encoding="utf-8")
    return Run(
        config,
        directory,
        reply,
        seconds,
        payments.charges(dsn, config.run_id),
        email.sends(dsn, config.run_id),
        [json.loads(line) for line in text.splitlines()],
    )


@pytest.fixture(scope="module")
def matrix(
    dsn: str,
    agent_host: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[tuple[str, str], Run]:
    root = tmp_path_factory.mktemp("harness")
    tag = uuid.uuid4().hex[:8]
    configs = [
        RunConfig(run_id=f"w1-{fault}-{mode}-{tag}", durability=mode, fault=fault)
        for fault in FAULTS
        for mode in DURABILITIES
    ]
    with ThreadPoolExecutor(PARALLEL_RUNS) as pool:
        runs = list(pool.map(lambda config: run_once(dsn, agent_host, root, config), configs))
    return {(run.config.fault, run.config.durability): run for run in runs}


def test_ac5_the_agent_host_is_healthy_and_reaches_both_services(agent_host: str) -> None:
    with AgentHostClient(agent_host) as client:
        assert client.health() == {
            "service": "agent-host",
            "status": "ok",
            "services": {"payments": "ok", "email": "ok"},
        }


@pytest.mark.parametrize("durability", DURABILITIES)
@pytest.mark.parametrize("fault", FAULTS)
def test_ac6_the_run_completes_within_its_bound_and_leaves_its_run_directory(
    matrix: dict[tuple[str, str], Run], fault: str, durability: str
) -> None:
    run = matrix[(fault, durability)]
    assert run.reply["status"] == "run_complete", run.reply
    assert run.seconds < RUN_BOUND_S
    for name in ("config.json", "versions.json", "events.jsonl"):
        assert (run.directory / name).is_file(), name
    assert (
        RunConfig.from_json(json.loads((run.directory / "config.json").read_text())) == run.config
    )
    for event in run.events:
        assert set(contract.EVENT_FIELDS) <= set(event) and event["event"] in contract.EVENTS
    names = [event["event"] for event in run.events]
    worker_fault = fault in contract.WORKER_CRASH_POINTS
    # One crash at the run's own point, one restart, for a worker fault; none otherwise.
    assert names.count("crash") == names.count("restart") == int(worker_fault), names
    assert run.reply["restarts"] == int(worker_fault)
    if worker_fault:
        crash = next(event for event in run.events if event["event"] == "crash")
        assert (crash["signal"], crash["point"], crash["node"]) == ("SIGKILL", fault, "charge")
    assert names[0] == "run_start" and names[-1] == "run_complete"


@pytest.mark.parametrize(("fault", "durability"), sorted(ESTABLISHED))
def test_ac6_the_established_counts_hold(
    matrix: dict[tuple[str, str], Run], fault: str, durability: str
) -> None:
    run = matrix[(fault, durability)]
    charges, emails = ESTABLISHED[(fault, durability)]
    assert run.charges == charges, (fault, durability, run.charges, run.emails, run.events)
    if emails is not None:
        assert run.emails == emails, (fault, durability, run.charges, run.emails)


def test_ac6_records_every_count(
    matrix: dict[tuple[str, str], Run], capsys: pytest.CaptureFixture[str]
) -> None:
    """Prints the matrix: the T2 and T3 rows are the record the PR carries."""
    lines = [
        f"W1 fault matrix ({os.environ.get('EOA_LAUNCHER')}): charges/emails, restarts, seconds"
    ]
    for fault in FAULTS:
        cells = [
            f"{mode} {run.charges}/{run.emails} r{run.reply['restarts']} {run.seconds:.1f}s"
            for mode in DURABILITIES
            for run in [matrix[(fault, mode)]]
        ]
        marker = "recorded" if fault in RECORDED else "asserted"
        lines.append(f"  {fault:<4} {marker:<8} | " + " | ".join(cells))
    with capsys.disabled():
        print("\n" + "\n".join(lines))
    assert len(matrix) == len(FAULTS) * len(DURABILITIES)
