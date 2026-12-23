"""The running stack, as the harness reaches it under either launcher (ADR 0005, Section 4).

`LiveStack.from_env` finds the stack where the launcher put it: the tool services at
`contract.service_url`, the agent host at `eoa.runtime.client.agent_host_url`, and the Postgres
of both ledgers and of the checkpointer at `EOA_PG_DSN`. Under Compose those are the stack's
services; under all-in-one, the processes `docker/allinone.sh` started beside the harness. The
harness itself runs the same code under both.

**Every wait is bounded twice.** Each step of a run that reaches the stack has a deadline of
its own, which the harness keeps itself (`Bounds`, `within`): the step runs in a thread, and when
the deadline passes without a result the step is a `StackError` that names it, whatever the peer
does or fails to do. Under that deadline each client has its own, shorter timeouts, which give
the more exact error when they apply:

- an HTTP call: httpx's timeout, which bounds each of its phases (connect, write, read), not the
  call as a whole: `eoa.services.client.TIMEOUT_S` for a service, `RUN_BOUND_S` for the agent
  host, which is above the longest the supervisor lets a run take (4 workers of 60 s each);
- a read of Postgres: `CONNECT_TIMEOUT_S` for each connection, and a `statement_timeout` of
  `STATEMENT_TIMEOUT_S` for each statement, which the server keeps. Both readers set it: the
  ledgers are read through `eoa.services.postgres.PostgresLedger` over a connection string that
  carries it (`bounded_dsn`), the final state over a connection of this module.

Only the deadline bounds a peer that sends a reply slowly for ever, and a Postgres whose host
stops answering without closing the connection. A step past its deadline leaves its thread
behind, a daemon thread: the run is a `HarnessError`, the shard stops, and the process ends.
The harness starts no subprocess, and its other waits are reads and writes of local files.

psycopg needs libpq, which the native tier lacks: `bounded_dsn`, `read_ledger` and `read_state`
import it when they are called, so this module loads without it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from types import TracebackType
from typing import Any, Self

import httpx

from eoa.harness import StackError
from eoa.runtime.client import RUN_TIMEOUT_S, AgentHostClient, agent_host_url
from eoa.services.client import TIMEOUT_S, ServiceClient
from eoa.services.contract import SERVICES, RunConfig, Variants, service_url
from eoa.services.ledger import Effect

# The bound on one run, from its request to the agent host's reply.
RUN_BOUND_S = RUN_TIMEOUT_S
CONNECT_TIMEOUT_S = 5
STATEMENT_TIMEOUT_S = 30.0

LedgerReader = Callable[[str], Sequence[Effect]]
StateReader = Callable[[str], Mapping[str, Any]]


@dataclass(frozen=True)
class Bounds:
    """The deadline of each step that reaches the stack, in seconds, and the statement timeout.

    Each deadline is above the timeouts of the client it covers, so the client's own error comes
    first when it applies. A read of Postgres opens up to two connections and runs a statement
    on each, hence `postgres_s`; `statement_s` is the `statement_timeout` of those connections.
    """

    variants_s: float = TIMEOUT_S + 5
    run_s: float = RUN_BOUND_S + 15
    events_s: float = 60.0
    postgres_s: float = 2 * (CONNECT_TIMEOUT_S + STATEMENT_TIMEOUT_S) + 5
    statement_s: float = STATEMENT_TIMEOUT_S


def within[T](seconds: float, what: str, call: Callable[[], T]) -> T:
    """The result of `call`, or a `StackError` once `seconds` passed without one.

    `call` runs in a daemon thread. Past the deadline the thread is left behind: nothing can
    stop a thread that waits on a peer, and the harness stops the shard on this error.
    """
    results: list[T] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.append(call())
        except BaseException as error:
            # Handed to the caller, below.
            errors.append(error)

    thread = threading.Thread(target=run, name=f"eoa.harness: {what}", daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise StackError(f"{what} did not end within its bound of {seconds:g} s")
    if errors:
        raise errors[0]
    return results[0]


def bounded_dsn(dsn: str, statement_timeout_s: float = STATEMENT_TIMEOUT_S) -> str:
    """`dsn` with a `statement_timeout`, so the server ends a statement that waits too long.

    An `options` of `dsn` itself is replaced: the harness's Postgres is the launcher's, whose
    address carries none.
    """
    from psycopg.conninfo import make_conninfo

    return make_conninfo(dsn, options=f"-c statement_timeout={round(statement_timeout_s * 1000)}")


def read_ledger(
    dsn: str, run_id: str, *, statement_timeout_s: float = STATEMENT_TIMEOUT_S
) -> list[Effect]:
    """The run's rows of both ledgers in the database `dsn` names: each service's, oldest first."""
    import psycopg

    from eoa.services.postgres import PostgresLedger

    try:
        bounded = bounded_dsn(dsn, statement_timeout_s)
        return [
            effect for name in SERVICES for effect in PostgresLedger(bounded, name).effects(run_id)
        ]
    except psycopg.Error as error:
        raise StackError(f"the ledgers of {run_id} could not be read: {error!r}") from error


def read_state(
    dsn: str, run_id: str, *, statement_timeout_s: float = STATEMENT_TIMEOUT_S
) -> dict[str, Any]:
    """The channel values of the latest checkpoint of thread `run_id`; `{}` without one."""
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver
    from psycopg.rows import DictRow, dict_row

    conn: psycopg.Connection[DictRow]
    try:
        with psycopg.Connection.connect(
            bounded_dsn(dsn, statement_timeout_s),
            autocommit=True,
            prepare_threshold=0,
            row_factory=dict_row,
            connect_timeout=CONNECT_TIMEOUT_S,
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
        bounds: Bounds | None = None,
    ) -> None:
        self._services = dict(services)
        self._agent = agent
        self._read_ledger = read_ledger
        self._read_state = read_state
        self._bounds = bounds or Bounds()

    @classmethod
    def from_env(cls, env: Mapping[str, str], bounds: Bounds | None = None) -> Self:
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
        bounds = bounds or Bounds()
        return cls(
            services={name: ServiceClient(url) for name, url in urls.items()},
            agent=AgentHostClient(agent_url, timeout_s=RUN_BOUND_S),
            read_ledger=partial(read_ledger, dsn, statement_timeout_s=bounds.statement_s),
            read_state=partial(read_state, dsn, statement_timeout_s=bounds.statement_s),
            bounds=bounds,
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
        what = f"setting the variants of {service} for {run_id}"
        try:
            within(
                self._bounds.variants_s,
                what,
                lambda: self._services[service].set_variants(run_id, variants),
            )
        except (httpx.HTTPError, ValueError) as error:
            raise StackError(
                f"could not set the variants of {service} for {run_id}: {error!r}"
            ) from error

    def run(self, config: RunConfig) -> Mapping[str, Any]:
        what = f"the run {config.run_id} on the agent host"
        try:
            return within(self._bounds.run_s, what, lambda: self._agent.run(config))
        except (httpx.HTTPError, ValueError) as error:
            raise StackError(
                f"the agent host did not run {config.run_id} (its bound is {RUN_BOUND_S:.0f} s):"
                f" {error!r}"
            ) from error

    def events(self, run_id: str) -> str:
        what = f"reading the events of {run_id} from the agent host"
        try:
            return within(self._bounds.events_s, what, lambda: self._agent.events(run_id))
        except httpx.HTTPError as error:
            raise StackError(f"the agent host gave no events of {run_id}: {error!r}") from error

    def ledger(self, run_id: str) -> Sequence[Effect]:
        what = f"reading the ledgers of {run_id}"
        return within(self._bounds.postgres_s, what, lambda: self._read_ledger(run_id))

    def state(self, run_id: str) -> Mapping[str, Any]:
        what = f"reading the final state of {run_id}"
        return within(self._bounds.postgres_s, what, lambda: self._read_state(run_id))
