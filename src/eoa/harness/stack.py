"""The running stack, as the harness reaches it under either launcher (ADR 0005, Section 4).

`LiveStack.from_env` finds the stack where the launcher put it: the tool services at
`contract.service_url`, the agent host at `eoa.runtime.client.agent_host_url`, and the Postgres
of both ledgers and of the checkpointer at `EOA_PG_DSN`. Under Compose those are the stack's
services; under all-in-one, the processes `docker/allinone.sh` started beside the harness. The
harness itself runs the same code under both.

Every wait is bounded: a service call by `eoa.services.client.TIMEOUT_S`, the run by
`RUN_BOUND_S`, which is above the longest the supervisor lets a run take (4 workers of 60 s
each), a connection to Postgres by `CONNECT_TIMEOUT_S` and a query by `STATEMENT_TIMEOUT_S`.
Whatever fails, or passes its bound, is a `StackError` that names the step.

psycopg needs libpq, which the native tier lacks: `read_ledger` and `read_state` import it when
they are called, so this module loads without it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from types import TracebackType
from typing import Any, Self

import httpx

from eoa.harness import StackError
from eoa.runtime.client import RUN_TIMEOUT_S, AgentHostClient, agent_host_url
from eoa.services.client import ServiceClient
from eoa.services.contract import SERVICES, RunConfig, Variants, service_url
from eoa.services.ledger import Effect

# The bound on one run, from its request to the agent host's reply.
RUN_BOUND_S = RUN_TIMEOUT_S
CONNECT_TIMEOUT_S = 5
STATEMENT_TIMEOUT_S = 30

LedgerReader = Callable[[str], Sequence[Effect]]
StateReader = Callable[[str], Mapping[str, Any]]


def read_ledger(dsn: str, run_id: str) -> list[Effect]:
    """The run's rows of both ledgers in the database `dsn` names: each service's, oldest first."""
    import psycopg

    from eoa.services.postgres import PostgresLedger

    try:
        return [effect for name in SERVICES for effect in PostgresLedger(dsn, name).effects(run_id)]
    except psycopg.Error as error:
        raise StackError(f"the ledgers of {run_id} could not be read: {error!r}") from error


def read_state(dsn: str, run_id: str) -> dict[str, Any]:
    """The channel values of the latest checkpoint of thread `run_id`; `{}` without one."""
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import DictRow, dict_row

    conn: psycopg.Connection[DictRow]
    try:
        with psycopg.Connection.connect(
            dsn,
            autocommit=True,
            prepare_threshold=0,
            row_factory=dict_row,
            connect_timeout=CONNECT_TIMEOUT_S,
            options=f"-c statement_timeout={STATEMENT_TIMEOUT_S * 1000}",
        ) as conn:
            found = PostgresSaver(conn).get_tuple({"configurable": {"thread_id": run_id}})
    except psycopg.Error as error:
        raise StackError(f"the final state of {run_id} could not be read: {error!r}") from error
    return {} if found is None else dict(found.checkpoint["channel_values"])


class LiveStack:
    """A running stack: `eoa.harness.run.Stack` over its services, agent host and Postgres."""

    def __init__(
        self,
        services: Mapping[str, ServiceClient],
        agent: AgentHostClient,
        read_ledger: LedgerReader,
        read_state: StateReader,
    ) -> None:
        self._services = dict(services)
        self._agent = agent
        self._read_ledger = read_ledger
        self._read_state = read_state

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Self:
        """The stack of the launcher whose environment `env` is."""
        dsn = env.get("EOA_PG_DSN")
        if not dsn:
            raise StackError(
                "EOA_PG_DSN must name the Postgres database of the ledgers and the checkpoints"
            )
        try:
            urls = {name: service_url(name, env) for name in SERVICES}
            agent_url = agent_host_url(env)
        except LookupError as error:
            raise StackError(f"the stack is not where a launcher puts it: {error}") from error
        return cls(
            services={name: ServiceClient(url) for name, url in urls.items()},
            agent=AgentHostClient(agent_url, timeout_s=RUN_BOUND_S),
            read_ledger=partial(read_ledger, dsn),
            read_state=partial(read_state, dsn),
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        for service in self._services.values():
            service.close()
        self._agent.close()

    def set_variants(self, service: str, run_id: str, variants: Variants) -> None:
        try:
            self._services[service].set_variants(run_id, variants)
        except (httpx.HTTPError, ValueError) as error:
            raise StackError(
                f"could not set the variants of {service} for {run_id}: {error!r}"
            ) from error

    def run(self, config: RunConfig) -> Mapping[str, Any]:
        try:
            return self._agent.run(config)
        except (httpx.HTTPError, ValueError) as error:
            raise StackError(
                f"the agent host did not run {config.run_id} (its bound is {RUN_BOUND_S:.0f} s):"
                f" {error!r}"
            ) from error

    def events(self, run_id: str) -> str:
        try:
            return self._agent.events(run_id)
        except httpx.HTTPError as error:
            raise StackError(f"the agent host gave no events of {run_id}: {error!r}") from error

    def ledger(self, run_id: str) -> Sequence[Effect]:
        return self._read_ledger(run_id)

    def state(self, run_id: str) -> Mapping[str, Any]:
        return self._read_state(run_id)
