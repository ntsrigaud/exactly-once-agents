"""The process of the web application: `python -m eoa.app` (ADR 0012, Sections 1, 3 and 7).

It reads its settings from the environment, creates the application's four tables when they do
not exist, and serves the application with uvicorn, with no access log, as the tool services
are served. Beside the first requests it sends the model one warm-up request (Section 11), and
`GET /health` answers 503 until that one has ended, so a start that waits for a healthy
application ends once the model has read what all requests share.

- `EOA_PG_DSN`: the stack's Postgres database. It never holds the password.
- `PGPASSWORD`: the password, which libpq reads. Unset or empty, the application refuses to
  start, so the application's stack can never run on trust (Section 7).
- `EOA_APP_HOSTS`: the `Host` values it accepts (`eoa.app.guard.allowed_hosts`). Set and empty,
  or with an entry that has no port, the application refuses to start.
- `EOA_AGENT_HOST_URL`, or the Compose launcher: the agent host, which runs each confirmed run
  and whose events the lookup reads.
- `EOA_PAYMENTS_URL` and `EOA_EMAIL_URL`, or the Compose launcher: the tool services, on which
  it sets a run's variants before it sends the run.
- `EOA_LLM_URL` (default `http://llm:8080`): the model service, asked once for each request
  and once at the start.
- `EOA_APP_BIND_HOST` (default `127.0.0.1`) and `EOA_APP_BIND_PORT` (default 8000): where it
  listens. They are not `EOA_APP_PORT`, the port Compose publishes, which only the Compose file
  knows and which reaches the application through `EOA_APP_HOSTS` alone.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from threading import Event
from typing import Any, Protocol

import uvicorn
from fastapi import FastAPI
from starlette.types import ASGIApp

from eoa.app.guard import allowed_hosts
from eoa.app.runs import LOOKUP_TIMEOUT_S
from eoa.app.starts import Starter
from eoa.app.web import create_app
from eoa.model.live import LiveChatModel
from eoa.runtime.client import RUN_TIMEOUT_S, AgentHostClient, agent_host_url
from eoa.services.client import ServiceClient
from eoa.services.contract import SERVICES, RunConfig, service_url

PORT = 8000
# The model service's address in `deploy/compose.app.yaml`.
LLM_URL = "http://llm:8080"
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"

log = logging.getLogger("eoa.app")


@dataclass(frozen=True)
class Settings:
    """What the process needs from its environment, each value checked."""

    dsn: str
    hosts: frozenset[str]
    agent_host: str
    services: dict[str, str]
    llm: str
    bind_host: str
    bind_port: int


def settings(env: Mapping[str, str]) -> Settings:
    """The settings `env` gives; a `SystemExit` that names what is missing or wrong.

    The message names the variable and the rule, never a value.
    """
    dsn = env.get("EOA_PG_DSN")
    if not dsn:
        raise SystemExit("app: EOA_PG_DSN must name the stack's Postgres database")
    if not env.get("PGPASSWORD"):
        raise SystemExit(
            "app: PGPASSWORD must hold the Postgres password: the application does not start"
            " without one (ADR 0012, Section 7)"
        )
    try:
        hosts = allowed_hosts(env)
    except ValueError as error:
        raise SystemExit(f"app: {error}") from None
    try:
        agent_host = agent_host_url(env)
        services = {name: service_url(name, env) for name in SERVICES}
    except LookupError as error:
        raise SystemExit(f"app: {error}") from None
    try:
        bind_port = int(env.get("EOA_APP_BIND_PORT") or PORT)
    except ValueError:
        raise SystemExit("app: EOA_APP_BIND_PORT must be a port number") from None
    return Settings(
        dsn=dsn,
        hosts=hosts,
        agent_host=agent_host,
        services=services,
        llm=env.get("EOA_LLM_URL") or LLM_URL,
        bind_host=env.get("EOA_APP_BIND_HOST") or "127.0.0.1",
        bind_port=bind_port,
    )


def config(app: ASGIApp, host: str, port: int) -> uvicorn.Config:
    """The uvicorn configuration of the application: no access log (ADR 0012, Section 6)."""
    return uvicorn.Config(
        app,
        host=host,
        port=port,
        http="h11",
        loop="asyncio",
        lifespan="off",
        access_log=False,
        log_level="warning",
        timeout_graceful_shutdown=5,
    )


def application(found: Settings, model: LiveChatModel, warmed: Event) -> FastAPI:
    """The application on the stack's Postgres and agent host, its tables created. It is healthy
    once `warmed` is set."""
    # psycopg needs libpq: the store imports it when it connects, never when it loads.
    from eoa.app.postgres import PostgresStore

    store = PostgresStore(found.dsn)
    store.ensure()
    # Before any request: the wait for each run left `started` ended with the last process.
    left = store.interrupt_started()
    log.info("start: %d runs were left started and are interrupted", left)
    # A client of its own for the lookup, with the lookup's bound: the wait for a run's answer
    # has another, `RUN_TIMEOUT_S`.
    lookups = AgentHostClient(found.agent_host, timeout_s=LOOKUP_TIMEOUT_S)

    def set_variants(config: RunConfig) -> None:
        for name, variants in config.service_variants().items():
            with ServiceClient(found.services[name]) as service:
                service.set_variants(config.run_id, variants)

    def send(config: RunConfig) -> dict[str, Any]:
        with AgentHostClient(found.agent_host, timeout_s=RUN_TIMEOUT_S) as host:
            return host.run(config)

    return create_app(
        store,
        lookups.events,
        found.hosts,
        model=model,
        start=Starter(store, set_variants, send),
        warmed=warmed,
    )


class Server(Protocol):
    """What `serve_and_warm_up` needs of `uvicorn.Server`."""

    async def serve(self) -> None: ...


async def serve_and_warm_up(server: Server, model: LiveChatModel, warmed: Event) -> None:
    """Serve until the process is stopped, with the model's warm-up beside it on the same loop.

    `warmed` is set once the warm-up has ended, well or not. A stop does not wait for it.
    """

    async def warm_up() -> None:
        await model.warm_up()
        warmed.set()

    warming = asyncio.create_task(warm_up())
    await server.serve()
    warming.cancel()


def serve(env: Mapping[str, str]) -> None:
    found = settings(env)
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, stream=sys.stderr)
    # httpx logs each request's URL at INFO; a run's id is no secret, but nothing is needed.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    model, warmed = LiveChatModel(base_url=found.llm), Event()
    try:
        app = application(found, model, warmed)
    except Exception as error:
        # A driver's exception is named by its class, never by its message (Section 6).
        raise SystemExit(
            f"app: the tables could not be prepared on Postgres ({type(error).__name__}):"
            " check EOA_PG_DSN and PGPASSWORD, and Postgres's log"
        ) from None
    log.info("serving on %s:%d", found.bind_host, found.bind_port)
    server = uvicorn.Server(config(app, found.bind_host, found.bind_port))
    asyncio.run(serve_and_warm_up(server, model, warmed))


def main(argv: Sequence[str]) -> int:
    if argv:
        print("usage: python -m eoa.app", file=sys.stderr)
        return 64
    # Every peer is on the stack's own network: a proxy named by the environment (Docker passes the
    # host's on to a container) would carry a run's recipient off the stack. The clients of the
    # agent host and the services read these two; the model's adapter reads no environment.
    os.environ.update(NO_PROXY="*", no_proxy="*")
    serve(os.environ)
    return 0
