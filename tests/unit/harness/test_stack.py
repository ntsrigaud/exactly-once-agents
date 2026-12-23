"""The running stack as the harness reaches it (ticket 3.2, AC1: every wait bounded).

`eoa.harness.stack.LiveStack` sends each step of a run to the tool services, the agent host and
Postgres, and turns every failure of one into a `StackError` that names the step. The clients
here are stand-ins; the Postgres readers need libpq and run in
`tests/integration/test_harness.py`.
"""

from __future__ import annotations

import io
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from eoa.harness import HarnessError, StackError
from eoa.harness.matrix import Cell, Matrix, Shard
from eoa.harness.shard import run_shard
from eoa.harness.stack import (
    CONNECT_TIMEOUT_S,
    RUN_BOUND_S,
    STATEMENT_TIMEOUT_S,
    Bounds,
    LiveStack,
    within,
)
from eoa.runtime import client
from eoa.services import client as service_client
from eoa.services import contract
from eoa.services.contract import RunConfig, Variants

CONFIG = RunConfig.from_json({"run_id": "r-1", "durability": "sync", "fault": "none"})


class Service:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, Variants]] = []
        self.closed = False

    def set_variants(self, run_id: str, variants: Variants) -> Variants:
        if self.error:
            raise self.error
        self.calls.append((run_id, variants))
        return variants

    def close(self) -> None:
        self.closed = True


class Agent:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.closed = False

    def run(self, config: RunConfig) -> dict[str, Any]:
        if self.error:
            raise self.error
        return {"run_id": config.run_id, "status": "run_complete", "restarts": 0}

    def events(self, run_id: str) -> str:
        if self.error:
            raise self.error
        return '{"event": "run_start"}\n'

    def close(self) -> None:
        self.closed = True


def live(
    payments: Service | None = None, email: Service | None = None, agent: Agent | None = None
) -> LiveStack:
    return LiveStack(
        services={"payments": payments or Service(), "email": email or Service()},
        agent=agent or Agent(),
        read_ledger=lambda run_id: [],
        read_state=lambda run_id: {"run_id": run_id},
    )


def test_each_step_goes_to_its_part_of_the_stack() -> None:
    payments, email = Service(), Service()
    stack = live(payments, email)
    stack.set_variants("payments", "r-1", Variants(fault="lost_reply"))
    stack.set_variants("email", "r-1", Variants())
    assert payments.calls == [("r-1", Variants(fault="lost_reply"))]
    assert email.calls == [("r-1", Variants())]
    assert stack.run(CONFIG) == {"run_id": "r-1", "status": "run_complete", "restarts": 0}
    assert stack.events("r-1") == '{"event": "run_start"}\n'
    assert stack.ledger("r-1") == []
    assert stack.state("r-1") == {"run_id": "r-1"}


def test_close_closes_every_client() -> None:
    payments, email, agent = Service(), Service(), Agent()
    with live(payments, email, agent) as stack:
        assert isinstance(stack, LiveStack)
    assert (payments.closed, email.closed, agent.closed) == (True, True, True)


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("timed out"),
        httpx.HTTPStatusError(
            "409", request=httpx.Request("POST", "http://x"), response=httpx.Response(409)
        ),
    ],
)
def test_a_failure_of_the_stack_is_a_stack_error_naming_the_step(error: Exception) -> None:
    with pytest.raises(StackError, match="set the variants of email"):
        live(email=Service(error)).set_variants("email", "r-1", Variants())
    with pytest.raises(StackError, match="the agent host did not run r-1"):
        live(agent=Agent(error)).run(CONFIG)
    with pytest.raises(StackError, match="the agent host gave no events of r-1"):
        live(agent=Agent(error)).events("r-1")


def test_a_reply_that_is_not_json_is_a_stack_error() -> None:
    with pytest.raises(StackError, match="the agent host did not run r-1"):
        live(agent=Agent(ValueError("not JSON"))).run(CONFIG)


def test_the_run_is_bounded_by_the_agent_hosts_own_bound() -> None:
    # The supervisor ends a run within 4 workers of 60 s each; the client waits longer.
    assert RUN_BOUND_S == client.RUN_TIMEOUT_S
    assert RUN_BOUND_S > 4 * 60


# --- AC1: every wait bounded, by a deadline the harness keeps itself ----------------------------


def test_within_gives_the_result_and_passes_on_the_error() -> None:
    assert within(5, "a step", lambda: 7) == 7
    with pytest.raises(KeyError, match="gone"):
        within(5, "a step", lambda: {}["gone"])


def test_a_step_that_never_ends_is_a_stack_error_at_its_deadline() -> None:
    release = threading.Event()
    started = time.monotonic()
    try:
        with pytest.raises(StackError, match=r"reading the ledgers of r-1 did not end within"):
            within(0.2, "reading the ledgers of r-1", release.wait)
    finally:
        release.set()
    assert time.monotonic() - started < 5


def never(release: threading.Event) -> Callable[..., Any]:
    def wait(*args: Any) -> Any:
        release.wait()
        raise AssertionError("released: the test is over")

    return wait


@pytest.mark.parametrize("step", ["set_variants", "run", "events", "ledger", "state"])
def test_every_step_of_the_live_stack_has_a_deadline(
    step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A peer that accepts the call and never answers, whatever its client's own timeouts.
    release = threading.Event()
    payments, agent = Service(), Agent()
    monkeypatch.setattr(payments, "set_variants", never(release))
    monkeypatch.setattr(agent, "run", never(release))
    monkeypatch.setattr(agent, "events", never(release))
    short = Bounds(variants_s=0.2, run_s=0.2, events_s=0.2, postgres_s=0.2)
    stack = LiveStack(
        services={"payments": payments, "email": Service()},
        agent=agent,
        read_ledger=never(release),
        read_state=never(release),
        bounds=short,
    )
    calls: dict[str, Callable[[], Any]] = {
        "set_variants": lambda: stack.set_variants("payments", "r-1", Variants()),
        "run": lambda: stack.run(CONFIG),
        "events": lambda: stack.events("r-1"),
        "ledger": lambda: stack.ledger("r-1"),
        "state": lambda: stack.state("r-1"),
    }
    started = time.monotonic()
    try:
        with pytest.raises(StackError, match=r"r-1.* did not end within its bound of 0\.2 s"):
            calls[step]()
    finally:
        release.set()
    assert time.monotonic() - started < 5


def test_a_deadline_stops_the_shard_so_no_later_run_meets_the_abandoned_step(
    tmp_path: Path,
) -> None:
    # A step past its deadline leaves a thread that may still act on the stack. The harness
    # makes no run after it: the shard stops at once, without an aggregate, and the command
    # ends with status 2 (test_cli.py), which ends the process and the thread with it.
    release = threading.Event()
    ran: list[str] = []

    class Counting(Agent):
        def run(self, config: RunConfig) -> dict[str, Any]:
            ran.append(config.run_id)
            return super().run(config)

    stack = LiveStack(
        services={"payments": Service(), "email": Service()},
        agent=Counting(),
        read_ledger=never(release),
        read_state=lambda run_id: {},
        bounds=Bounds(postgres_s=0.2),
    )
    matrix = Matrix(name="m", runs=3, shards=1, cells=(Cell.parse("sync/none/none"),))
    try:
        with pytest.raises(HarnessError, match=r"p1-w1-sync-none-none-s000: reading the ledgers"):
            run_shard(matrix, Shard(1, 1), "p1", tmp_path, stack, {}, out=io.StringIO())
    finally:
        release.set()
    assert ran == ["p1-w1-sync-none-none-s000"]
    runs = tmp_path / contract.RUNS_ROOT
    assert not list(runs.glob("*.csv"))
    assert not (runs / "p1-w1-sync-none-none-s000" / "verdict.json").exists()


def test_each_deadline_is_above_the_timeouts_of_its_client() -> None:
    bounds = Bounds()
    assert bounds.variants_s > service_client.TIMEOUT_S
    assert bounds.run_s > RUN_BOUND_S
    assert bounds.statement_s == STATEMENT_TIMEOUT_S == 30
    # Two connections and a statement on each, for the two ledgers.
    assert bounds.postgres_s > 2 * (CONNECT_TIMEOUT_S + STATEMENT_TIMEOUT_S)
    assert max(bounds.variants_s, bounds.events_s, bounds.postgres_s) < bounds.run_s


def test_from_env_reaches_the_stack_of_the_launcher() -> None:
    env = {"EOA_LAUNCHER": "compose", "EOA_PG_DSN": "postgresql://postgres@postgres/postgres"}
    with LiveStack.from_env(env) as stack:
        assert isinstance(stack, LiveStack)


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        ({"EOA_LAUNCHER": "compose"}, "EOA_PG_DSN"),
        ({"EOA_PG_DSN": "postgresql://x"}, "EOA_PAYMENTS_URL"),
        (
            {
                "EOA_PG_DSN": "postgresql://x",
                "EOA_PAYMENTS_URL": "http://127.0.0.1:8001",
                "EOA_EMAIL_URL": "http://127.0.0.1:8002",
            },
            "EOA_AGENT_HOST_URL",
        ),
    ],
)
def test_from_env_names_what_the_launcher_did_not_give(env: dict[str, str], reason: str) -> None:
    with pytest.raises(StackError, match=reason):
        LiveStack.from_env(env)
