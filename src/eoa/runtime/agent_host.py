"""The agent host: runs each run it is sent, with a supervisor and its workers (plan Section 4.2).

`python -m eoa.runtime.agent_host` serves the HTTP API of `eoa.runtime.client` on
`EOA_AGENT_HOST_HOST` (default 127.0.0.1) and `EOA_AGENT_HOST_PORT` (default `PORT`). It first
creates the checkpointer's tables and the intent table of the fix (ADR 0007) in the Postgres
database `EOA_PG_DSN` names, once, so the workers never race to create them, and a second
start changes nothing. Each run request runs in its own thread: the supervisor
(`eoa.runtime.supervisor`) starts and restarts the run's workers as children of this process,
and the reply goes out only once every one of them is reaped. At most `MAX_RUNS` runs (or
`EOA_AGENT_HOST_RUNS`) run at once; a further request waits for a slot. A crash point kills only
its own worker: the agent host and the other runs go on.

The agent host keeps its state under `EOA_AGENT_HOST_DIR` (default `/tmp/eoa-agent-host`): each
run's `events.jsonl` in its run directory (`contract.run_dir`) and the workers' logs under
`workers/`. It signals only its own children, from Python. On SIGTERM it kills and reaps the
workers of the runs in flight before it exits. None outlives it, unless a worker's start
(its `Popen`) has not ended `supervisor.STOP_WAIT_S` plus `LATE_START_WAIT_S` (9 s) after the
SIGTERM: the agent host then says so on standard error and exits, and that worker can outlive
it. What stops it would have killed it 1 s later, with every worker still alive then orphaned.

`python -m eoa.runtime.agent_host health` checks the agent host on this host (the Compose
healthcheck); `python -m eoa.runtime.agent_host launch <command...>` runs a command beside it
(`eoa.runtime.launch`, the all-in-one launcher).
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FrameType
from typing import Any

import httpx

from eoa.runtime import supervisor
from eoa.runtime.client import HEALTH_PATH, PORT, RUNS_PATH, SERVICE
from eoa.services.client import ServiceClient
from eoa.services.contract import SERVICES, RunConfig, run_dir, service_url

MAX_RUNS = 4
STATE_DIR = "/tmp/eoa-agent-host"
SERVICE_HEALTH_TIMEOUT_S = 2.0
HEALTH_TIMEOUT_S = 5.0
# The second wait of a stop (ticket #137): how long `AgentHost.stop` waits, after a
# `Workers.stop` that gave up its own wait (`supervisor.STOP_WAIT_S`), for the starts still in
# flight to end, each by killing and reaping its own worker. What stops the agent host sends
# SIGTERM, then SIGKILL `launch.STOP_TIMEOUT_S` (10 s) later, as does Compose
# (`stop_grace_period` of the `agent-host` service): the two waits take at most 5 s + 4 s, and
# `STOP_REST_S` is left for the rest of the stop, which is short: between the waits, a SIGKILL
# and a reap per live worker, at most `MAX_RUNS`; after them one line, `server_close`, and the
# interpreter's exit. A test holds the sum equal to the launcher's bound, and another holds
# both against the Compose file, so none of the four changes alone.
LATE_START_WAIT_S = 4.0
STOP_REST_S = 1.0

__all__ = ["PORT", "AgentHost", "main", "make_server"]

Reply = tuple[int, str, bytes]  # status, content type, body


def check_services(env: Mapping[str, str]) -> dict[str, str]:
    """Each tool service's health from here: `ok`, or why it is not."""
    found: dict[str, str] = {}
    for name in SERVICES:
        try:
            with ServiceClient(service_url(name, env), SERVICE_HEALTH_TIMEOUT_S) as client:
                status = client.health().get("status")
            found[name] = "ok" if status == "ok" else f"status {status!r}"
        except (LookupError, httpx.HTTPError, ValueError) as error:
            found[name] = f"unreachable: {error!r}"
    return found


def _json(status: int, data: Any) -> Reply:
    return status, "application/json", json.dumps(data).encode("utf-8")


class AgentHost:
    """What the agent host does for each request, apart from HTTP."""

    def __init__(
        self,
        state_dir: Path,
        env: Mapping[str, str],
        *,
        argv: supervisor.WorkerArgv = supervisor.worker_argv,
        services: Callable[[], dict[str, str]] | None = None,
        max_runs: int = MAX_RUNS,
        max_restarts: int = supervisor.MAX_RESTARTS,
        timeout_s: float = supervisor.WORKER_TIMEOUT_S,
        late_start_wait_s: float = LATE_START_WAIT_S,
        holds_checkpoint: supervisor.HoldsCheckpoint | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.env = dict(env)
        self.argv = argv
        # What a run's thread holds at a restart, for the `resume` field of its events: the
        # checkpointer of `env` unless a test gives its own (`supervisor.checkpoint_probe`).
        self.holds_checkpoint = holds_checkpoint or supervisor.checkpoint_probe(self.env)
        self.services = services or (lambda: check_services(self.env))
        self.max_restarts = max_restarts
        self.timeout_s = timeout_s
        self.late_start_wait_s = late_start_wait_s
        self._slots = threading.BoundedSemaphore(max_runs)
        self._lock = threading.Lock()
        self._started: set[str] = set()
        self._workers = supervisor.Workers()

    def stop(self) -> None:
        """Kill and reap the workers of every run in flight; later runs start none (AC4).

        Two waits, both bounded (ticket #137). `Workers.stop` waits at most
        `supervisor.STOP_WAIT_S` for the starts in flight, then kills and reaps the live
        workers. When it gave that wait up, a start that ends later kills and reaps its own
        worker, on its request thread, a daemon thread that ends with the process: so this
        stop then waits at most `late_start_wait_s` more for those starts to end, and its
        caller exits only after that. With no start left, the usual case, the second wait
        takes no time.

        At the second bound it writes one line to standard error and returns. A worker of a
        start it names can then outlive the agent host: its `Popen` has not returned, so there
        is no pid to signal and no call to cancel, and the thread that would kill the worker
        ends when the process does. Waiting longer would not help either: what stops the agent
        host kills it `STOP_REST_S` later, and under Compose the worker dies with the
        container.
        """
        self._workers.stop()
        left = self._workers.wait_for_late_starts(self.late_start_wait_s)
        if left:
            supervisor.report(
                f"agent-host: stop gave up its second wait after {self.late_start_wait_s:g} s "
                f"for the starts in flight; starts not ended: {left}; their workers can "
                "outlive the agent host"
            )

    def events_path(self, run_id: str) -> Path:
        return run_dir(self.state_dir, run_id) / "events.jsonl"

    def health(self) -> Reply:
        services = self.services()
        ok = all(status == "ok" for status in services.values())
        return _json(
            200 if ok else 503,
            {"service": SERVICE, "status": "ok" if ok else "down", "services": services},
        )

    def run(self, body: bytes) -> Reply:
        try:
            data = json.loads(body)
            if not isinstance(data, dict):
                raise ValueError("a run request is a JSON object")
            config = RunConfig.from_json(data)
        except (ValueError, TypeError) as error:
            return _json(422, {"error": str(error)})
        with self._lock:
            if config.run_id in self._started or self.events_path(config.run_id).exists():
                return _json(409, {"error": f"run {config.run_id} was run already"})
            self._started.add(config.run_id)
        with self._slots:
            events = supervisor.Events(self.events_path(config.run_id), config.run_id)
            outcome = supervisor.supervise(
                config,
                events,
                self.state_dir / "workers",
                self.env,
                argv=self.argv,
                max_restarts=self.max_restarts,
                timeout_s=self.timeout_s,
                workers=self._workers,
                holds_checkpoint=self.holds_checkpoint,
            )
        return _json(200, outcome.to_json())

    def events(self, run_id: str) -> Reply:
        try:
            path = self.events_path(run_id)
        except ValueError as error:
            return _json(404, {"error": str(error)})
        if not path.is_file():
            return _json(404, {"error": f"no run {run_id}"})
        return 200, "application/x-ndjson", path.read_bytes()


def make_server(host: str, port: int, agent: AgentHost) -> ThreadingHTTPServer:
    """The HTTP server of `agent`; one thread per request, so runs go side by side."""

    class Handler(BaseHTTPRequestHandler):
        def _send(self, reply: Reply) -> None:
            status, content_type, body = reply
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parts = self.path.split("?")[0].strip("/").split("/")
            if self.path == HEALTH_PATH:
                self._send(agent.health())
            elif len(parts) == 3 and parts[0] == RUNS_PATH.strip("/") and parts[2] == "events":
                self._send(agent.events(parts[1]))
            else:
                self._send(_json(404, {"error": f"no {self.path}"}))

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path == RUNS_PATH:
                self._send(agent.run(body))
            else:
                self._send(_json(404, {"error": f"no {self.path}"}))

        def log_message(self, *args: Any) -> None:
            """No access log: the run's events are its record."""

    return ThreadingHTTPServer((host, port), Handler)


def port(env: Mapping[str, str]) -> int:
    return int(env.get("EOA_AGENT_HOST_PORT") or PORT)


def _stop(signum: int, frame: FrameType | None) -> None:
    raise SystemExit(0)


def serve(env: Mapping[str, str], *, argv: supervisor.WorkerArgv = supervisor.worker_argv) -> None:
    """Serve until SIGTERM; `argv` is the command of a run's worker, as for `AgentHost`."""
    dsn = env.get("EOA_PG_DSN")
    if not dsn:
        raise SystemExit("agent-host: EOA_PG_DSN must name the checkpointer's Postgres database")
    # psycopg needs libpq: imported only to serve, so `health` and the unit tests run without it.
    from eoa.runtime.postgres import ensure_intent_table, setup

    setup(dsn)
    # The intent log of the fix (ADR 0007, Section 2), created the same way and in the same
    # place: once, before any run is served, whatever the fix values of the runs to come.
    ensure_intent_table(dsn)
    host = env.get("EOA_AGENT_HOST_HOST") or "127.0.0.1"
    state = Path(env.get("EOA_AGENT_HOST_DIR") or STATE_DIR)
    agent = AgentHost(
        state, env, argv=argv, max_runs=int(env.get("EOA_AGENT_HOST_RUNS") or MAX_RUNS)
    )
    server = make_server(host, port(env), agent)
    signal.signal(signal.SIGTERM, _stop)
    print(
        json.dumps({"service": SERVICE, "host": host, "port": server.server_address[1]}), flush=True
    )
    try:
        server.serve_forever()
    finally:
        # The request threads are daemon threads, which end with this process: their workers
        # die and are reaped here, not orphaned when it exits. A worker whose start has not
        # ended when the stop has spent both its waits is the exception, and the stop has
        # said so on standard error (`AgentHost.stop`). The server is closed however the stop
        # ends.
        try:
            agent.stop()
        finally:
            server.server_close()


def health_check(url: str) -> int:
    """0 when the agent host at `url` is healthy, 1 otherwise; prints the reason."""
    try:
        reply = httpx.get(url.rstrip("/") + HEALTH_PATH, timeout=HEALTH_TIMEOUT_S)
    except httpx.HTTPError as error:
        print(f"health: {url} unreachable: {error!r}", file=sys.stderr)
        return 1
    print(reply.text)
    if reply.status_code != 200:
        print(f"health: {url} answered {reply.status_code}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str]) -> int:
    env = os.environ
    if not argv:
        serve(env)
        return 0
    if list(argv) == ["health"]:
        return health_check(f"http://127.0.0.1:{port(env)}")
    if argv[0] == "launch":
        from eoa.runtime import launch

        return launch.main(argv[1:])
    print("usage: python -m eoa.runtime.agent_host [health | launch <command...>]", file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
