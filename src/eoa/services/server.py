"""The process of a tool service: `python -m eoa.services.<name> [health]` (ADR 0005).

With no argument it serves the service's app with uvicorn: it creates its two tables, the
ledger table and the dedup table (ADR 0007, Section 4), when they do not exist in the Postgres
database `EOA_PG_DSN` names, then listens on `EOA_SERVICE_HOST` (default 127.0.0.1) and
`EOA_SERVICE_PORT` (default the service's port in `contract.SERVICE_PORTS`). With `health`
it checks the service on that port of this host and exits 0 when it is healthy, 1 otherwise:
the Compose healthcheck and `eoa.services.launch` run it.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence

import httpx
import uvicorn

from eoa.services.app import ASGIApp, create_app
from eoa.services.contract import HEALTH_PATH, SERVICE_PORTS, SERVICES

HEALTH_TIMEOUT_S = 5.0


def config(app: ASGIApp, host: str, port: int) -> uvicorn.Config:
    """The uvicorn configuration of every service: h11 on asyncio, which `LostReply` needs."""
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


def port(service: str, env: Mapping[str, str]) -> int:
    return int(env.get("EOA_SERVICE_PORT") or SERVICE_PORTS[service])


def health_check(url: str, timeout_s: float = HEALTH_TIMEOUT_S) -> int:
    """0 when the service at `url` reports itself healthy, 1 otherwise; prints the reason."""
    try:
        reply = httpx.get(url.rstrip("/") + HEALTH_PATH, timeout=timeout_s)
    except httpx.HTTPError as error:
        print(f"health: {url} unreachable: {error!r}", file=sys.stderr)
        return 1
    print(reply.text)
    try:
        healthy = reply.status_code == 200 and reply.json().get("status") == "ok"
    except ValueError:  # a body that is not JSON: not one of our services
        healthy = False
    if not healthy:
        print(f"health: {url} answered {reply.status_code}", file=sys.stderr)
        return 1
    return 0


def serve(service: str, env: Mapping[str, str]) -> None:
    dsn = env.get("EOA_PG_DSN")
    if not dsn:
        raise SystemExit(f"{service}: EOA_PG_DSN must name the ledger's Postgres database")
    # psycopg needs libpq: imported only to serve, so `health` and the unit tests run without it.
    from eoa.services.postgres import PostgresLedger

    ledger = PostgresLedger(dsn, service)
    ledger.ensure()
    host = env.get("EOA_SERVICE_HOST") or "127.0.0.1"
    print(json.dumps({"service": service, "host": host, "port": port(service, env)}), flush=True)
    uvicorn.Server(config(create_app(service, ledger), host, port(service, env))).run()


def main(service: str, argv: Sequence[str]) -> int:
    if service not in SERVICES:
        raise ValueError(f"no service {service!r}; the services are {SERVICES}")
    env = os.environ
    if not argv:
        serve(service, env)
        return 0
    if list(argv) == ["health"]:
        return health_check(f"http://127.0.0.1:{port(service, env)}")
    print(f"usage: python -m eoa.services.{service} [health]", file=sys.stderr)
    return 64
