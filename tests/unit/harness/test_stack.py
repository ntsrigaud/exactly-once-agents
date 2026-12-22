"""The running stack as the harness reaches it (ticket 3.2, AC1: every wait bounded).

`eoa.harness.stack.LiveStack` sends each step of a run to the tool services, the agent host and
Postgres, and turns every failure of one into a `StackError` that names the step. The clients
here are stand-ins; the Postgres readers need libpq and run in
`tests/integration/test_harness.py`.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from eoa.harness import StackError
from eoa.harness.stack import RUN_BOUND_S, LiveStack
from eoa.runtime import client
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
