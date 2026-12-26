"""The process of the web application: `python -m eoa.app` (ADR 0012, Sections 1, 3 and 7).

It reads its settings from the environment, creates the application's four tables when they do
not exist, and serves the application with uvicorn, with no access log, as the tool services
are served.

- `EOA_PG_DSN`: the stack's Postgres database. It never holds the password.
- `PGPASSWORD`: the password, which libpq reads. Unset or empty, the application refuses to
  start, so the application's stack can never run on trust (Section 7).
- `EOA_APP_HOSTS`: the `Host` values it accepts (`eoa.app.guard.allowed_hosts`). Set and empty,
  or with an entry that has no port, the application refuses to start.
- `EOA_AGENT_HOST_URL`, or the Compose launcher: the agent host, whose events the lookup reads.
- `EOA_APP_BIND_HOST` (default `127.0.0.1`) and `EOA_APP_BIND_PORT` (default 8000): where it
  listens. They are not `EOA_APP_PORT`, the port Compose publishes, which only the Compose file
  knows and which reaches the application through `EOA_APP_HOSTS` alone.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import uvicorn
from fastapi import FastAPI
from starlette.types import ASGIApp

from eoa.app.guard import allowed_hosts
from eoa.app.runs import LOOKUP_TIMEOUT_S
from eoa.app.web import create_app
from eoa.runtime.client import AgentHostClient, agent_host_url

PORT = 8000
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


@dataclass(frozen=True)
class Settings:
    """What the process needs from its environment, each value checked."""

    dsn: str
    hosts: frozenset[str]
    agent_host: str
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
    except LookupError as error:
        raise SystemExit(f"app: {error}") from None
    try:
        bind_port = int(env.get("EOA_APP_BIND_PORT") or PORT)
    except ValueError:
        raise SystemExit("app: EOA_APP_BIND_PORT must be a port number") from None
    return Settings(dsn, hosts, agent_host, env.get("EOA_APP_BIND_HOST") or "127.0.0.1", bind_port)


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


def application(found: Settings) -> FastAPI:
    """The application on the stack's Postgres and agent host, its tables created."""
    # psycopg needs libpq: the store imports it when it connects, never when it loads.
    from eoa.app.postgres import PostgresStore

    store = PostgresStore(found.dsn)
    store.ensure()
    # A client of its own for the lookup, with the lookup's bound: the wait for a run's answer
    # (ticket 5.5) has another, `RUN_TIMEOUT_S`.
    lookups = AgentHostClient(found.agent_host, timeout_s=LOOKUP_TIMEOUT_S)
    return create_app(store, lookups.events, found.hosts)


def serve(env: Mapping[str, str]) -> None:
    found = settings(env)
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, stream=sys.stderr)
    # httpx logs each request's URL at INFO; a run's id is no secret, but nothing is needed.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        app = application(found)
    except Exception as error:
        # A driver's exception is named by its class, never by its message (Section 6).
        raise SystemExit(
            f"app: the tables could not be prepared on Postgres ({type(error).__name__}):"
            " check EOA_PG_DSN and PGPASSWORD, and Postgres's log"
        ) from None
    logging.getLogger("eoa.app").info("serving on %s:%d", found.bind_host, found.bind_port)
    uvicorn.Server(config(app, found.bind_host, found.bind_port)).run()


def main(argv: Sequence[str]) -> int:
    if argv:
        print("usage: python -m eoa.app", file=sys.stderr)
        return 64
    serve(os.environ)
    return 0
