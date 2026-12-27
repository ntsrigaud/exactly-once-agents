"""The process of the web application (ticket 5.3, #167, AC6 and AC7; ADR 0012, Sections 1, 6
and 7): what it reads from its environment, and what it refuses to start without.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from eoa.app import health, postgres, server
from eoa.app.starts import Starter
from eoa.app.store import MemoryStore
from eoa.model import live, validate
from eoa.model.live import LiveChatModel
from eoa.runtime.client import AgentHostClient
from eoa.services.client import ServiceClient

SRC = Path(__file__).resolve().parents[3] / "src"
DSN = "postgresql://postgres@postgres:5432/postgres"
ENV = {
    "EOA_PG_DSN": DSN,
    "PGPASSWORD": "a password of the stack",
    "EOA_AGENT_HOST_URL": "http://127.0.0.1:8003",
    "EOA_PAYMENTS_URL": "http://127.0.0.1:8001",
    "EOA_EMAIL_URL": "http://127.0.0.1:8002",
    "EOA_LLM_URL": "http://127.0.0.1:8080",
}


def test_the_settings_are_read_from_the_environment() -> None:
    found = server.settings({**ENV, "EOA_APP_HOSTS": "127.0.0.1:9000,localhost:9000"})
    assert found.llm == "http://127.0.0.1:8080"
    assert found.services == {
        "payments": "http://127.0.0.1:8001",
        "email": "http://127.0.0.1:8002",
    }
    assert found.dsn == DSN
    assert found.hosts == frozenset({"127.0.0.1:9000", "localhost:9000"})
    assert found.agent_host == "http://127.0.0.1:8003"
    assert (found.bind_host, found.bind_port) == ("127.0.0.1", 8000)


def test_the_defaults_are_the_compose_file_s_default_port_and_agent_host() -> None:
    env = {"EOA_PG_DSN": DSN, "PGPASSWORD": "x", "EOA_LAUNCHER": "compose"}
    found = server.settings(env)
    assert found.hosts == frozenset({"127.0.0.1:8000", "localhost:8000"})
    assert found.agent_host == "http://agent-host:8003"
    assert found.llm == "http://llm:8080"
    assert found.services == {"payments": "http://payments:8001", "email": "http://email:8002"}


def test_at_the_start_the_tables_exist_and_no_run_is_left_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR 0012, Section 2: every run that is `started` when the application starts becomes
    `interrupted`, before a request is served."""
    done: list[str] = []

    class Noting(MemoryStore):
        def __init__(self, dsn: str) -> None:
            super().__init__()
            done.append(dsn)

        def ensure(self) -> None:
            done.append("ensure")

        def interrupt_started(self) -> int:
            done.append("interrupt_started")
            return super().interrupt_started()

    monkeypatch.setattr(postgres, "PostgresStore", Noting)
    model, warmed = LiveChatModel(base_url=ENV["EOA_LLM_URL"]), threading.Event()
    app = server.application(server.settings(ENV), model, warmed)
    assert done == [DSN, "ensure", "interrupt_started"]
    held = app.state.eoa
    assert held.model is model
    assert held.warmed is warmed
    assert isinstance(held.start, Starter)


# --- the warm-up of the model (#190, AC1 and AC2) -------------------------------------------------

# `python -m eoa.app` with the store in memory: this tier has no Postgres.
IN_MEMORY = """
from eoa.app import postgres, server, store
postgres.PostgresStore = lambda dsn: store.MemoryStore()
raise SystemExit(server.main([]))
"""


class SlowModel:
    """A stand-in for the model service: it answers once `released` is set."""

    def __init__(self) -> None:
        self.asked, self.released = threading.Event(), threading.Event()
        self.bodies: list[dict[str, Any]] = []
        slow = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                sent = self.rfile.read(int(self.headers["Content-Length"]))
                slow.bodies.append(json.loads(sent))
                slow.asked.set()
                slow.released.wait(60)
                # The application may have gone meanwhile.
                with contextlib.suppress(OSError):
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")

            def log_message(self, *args: object) -> None:
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


@pytest.fixture
def slow_model() -> Iterator[SlowModel]:
    model = SlowModel()
    threading.Thread(target=model.server.serve_forever, daemon=True).start()
    yield model
    model.released.set()
    model.server.shutdown()
    model.server.server_close()


@dataclass
class Served:
    """The application as a process of its own."""

    process: subprocess.Popen[str]
    base: str

    def get(self, path: str) -> tuple[int, Any]:
        """The answer, once the process listens."""
        deadline = time.monotonic() + 30
        while True:
            try:
                reply = httpx.get(self.base + path, timeout=10, trust_env=False)
                return reply.status_code, reply.json()
            except httpx.ConnectError:
                assert self.process.poll() is None, self.process.communicate()
                assert time.monotonic() < deadline, "the application does not listen"
                time.sleep(0.05)

    def stopped(self) -> str:
        """Its output after a SIGTERM, which is how Compose stops it."""
        self.process.terminate()
        _, output = self.process.communicate(timeout=10)
        return output


@pytest.fixture
def served(slow_model: SlowModel) -> Iterator[Served]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"127.0.0.1:{port}"
    env = {**ENV, "EOA_LLM_URL": slow_model.url, "EOA_APP_BIND_PORT": str(port)}
    process = subprocess.Popen(
        [sys.executable, "-c", IN_MEMORY],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={"PYTHONPATH": str(SRC), "PATH": "", **env, "EOA_APP_HOSTS": base},
    )
    try:
        yield Served(process, f"http://{base}")
    finally:
        process.kill()
        process.communicate()


def test_health_is_503_until_the_warm_up_has_ended_and_other_requests_are_served(
    served: Served, slow_model: SlowModel
) -> None:
    assert served.get("/health") == (503, {"error": "warming_up"})
    assert slow_model.asked.wait(10)
    # The model has not answered, and the server does.
    assert served.get("/api/consent")[0] == 200
    assert served.get("/health") == (503, {"error": "warming_up"})
    slow_model.released.set()
    deadline = time.monotonic() + 10
    while served.get("/health") != (200, {"status": "ok"}):
        assert time.monotonic() < deadline, "the warm-up ended and the application is not healthy"
        time.sleep(0.05)
    output = served.stopped()
    assert output.count("warm-up done seconds=") == 1
    assert slow_model.bodies == [{**validate.request_body(live.WARM_UP_TEXT), "max_tokens": 1}]


def test_a_stop_during_the_warm_up_is_at_once_and_prints_no_error(
    served: Served, slow_model: SlowModel
) -> None:
    assert slow_model.asked.wait(30)
    assert served.get("/api/consent")[0] == 200
    output = served.stopped()
    assert "Traceback" not in output and "ERROR" not in output, output
    assert "warm-up" not in output, "a warm-up that was cut off has no outcome"


def test_the_warm_up_runs_beside_the_server_and_goes_with_it() -> None:
    """The same in this process, without a socket."""

    class Server:
        def __init__(self, stop: asyncio.Event) -> None:
            self.stop = stop

        async def serve(self) -> None:
            await self.stop.wait()

    async def scenario(answers: bool) -> bool:
        stop, warmed = asyncio.Event(), threading.Event()

        async def answer(request: httpx.Request) -> httpx.Response:
            if not answers:
                asyncio.get_running_loop().call_soon(stop.set)
                await asyncio.sleep(60)
            return httpx.Response(500)

        model = LiveChatModel(base_url="http://llm.test", transport=httpx.MockTransport(answer))
        serving = asyncio.create_task(server.serve_and_warm_up(Server(stop), model, warmed))
        if answers:
            await asyncio.wait_for(asyncio.to_thread(warmed.wait, 10), 15)
            stop.set()
        await asyncio.wait_for(serving, 10)
        return warmed.is_set()

    # A warm-up that failed has ended too: the application becomes healthy.
    assert asyncio.run(scenario(answers=True)) is True
    assert asyncio.run(scenario(answers=False)) is False


def test_where_it_listens_is_not_the_published_port() -> None:
    env = {**ENV, "EOA_APP_BIND_HOST": "0.0.0.0", "EOA_APP_BIND_PORT": "8000", "EOA_APP_PORT": "9"}
    found = server.settings(env)
    assert (found.bind_host, found.bind_port) == ("0.0.0.0", 8000)
    assert found.hosts == frozenset({"127.0.0.1:8000", "localhost:8000"})


@pytest.mark.parametrize("password", [None, ""])
def test_without_a_postgres_password_the_application_refuses_to_start(password: str | None) -> None:
    env = {name: value for name, value in ENV.items() if name != "PGPASSWORD"}
    if password is not None:
        env["PGPASSWORD"] = password
    with pytest.raises(SystemExit, match="PGPASSWORD"):
        server.settings(env)


@pytest.mark.parametrize("hosts", ["", "127.0.0.1", "127.0.0.1:8000,localhost"])
def test_with_an_empty_host_list_or_an_entry_without_a_port_it_refuses_to_start(hosts: str) -> None:
    with pytest.raises(SystemExit, match="EOA_APP_HOSTS"):
        server.settings({**ENV, "EOA_APP_HOSTS": hosts})


@pytest.mark.parametrize(
    "missing", ["EOA_PG_DSN", "EOA_AGENT_HOST_URL", "EOA_PAYMENTS_URL", "EOA_EMAIL_URL"]
)
def test_without_the_database_or_a_peer_s_address_it_refuses_to_start(missing: str) -> None:
    env = {name: value for name, value in ENV.items() if name != missing}
    with pytest.raises(SystemExit, match=missing):
        server.settings(env)


def test_a_bind_port_that_is_no_number_is_refused_without_its_value() -> None:
    with pytest.raises(SystemExit) as refused:
        server.settings({**ENV, "EOA_APP_BIND_PORT": "eighty-eighty"})
    assert "EOA_APP_BIND_PORT" in str(refused.value)
    assert "eighty-eighty" not in str(refused.value)


def test_a_refusal_names_the_variable_and_never_the_password_or_the_address() -> None:
    env = {**ENV, "EOA_APP_HOSTS": "secret.example"}
    with pytest.raises(SystemExit) as refused:
        server.settings(env)
    for value in (ENV["PGPASSWORD"], DSN, "secret.example"):
        assert value not in str(refused.value)


def test_a_start_that_fails_on_postgres_names_the_error_s_class_and_never_its_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fails(*given: object) -> None:
        raise ConnectionError("the driver's message")

    monkeypatch.setattr(server, "application", fails)
    with pytest.raises(SystemExit) as refused:
        server.serve(ENV)
    assert "ConnectionError" in str(refused.value)
    assert "the driver's message" not in str(refused.value)
    assert refused.value.__suppress_context__, "no traceback of the driver's error is printed"


def test_the_application_is_served_without_an_access_log() -> None:
    async def app(scope: object, receive: object, send: object) -> None:
        return None

    config = server.config(app, "127.0.0.1", 8000)
    assert config.access_log is False
    assert (config.host, config.port, config.lifespan) == ("127.0.0.1", 8000, "off")


@pytest.mark.parametrize(("status", "code"), [(200, 0), (503, 1), (400, 1)])
def test_the_health_check_s_program_asks_the_container_s_own_port(status: int, code: int) -> None:
    """What the Compose healthcheck runs: standard library alone, so each check stays small."""
    asked: list[tuple[str, str | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append((self.path, self.headers["Host"]))
            self.send_response(status)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            return None

    with HTTPServer(("127.0.0.1", 0), Handler) as peer:
        thread = threading.Thread(target=peer.handle_request)
        thread.start()
        port = peer.server_address[1]
        assert health.main({"EOA_APP_BIND_PORT": str(port)}) == code
        thread.join(10)
    assert asked == [("/health", f"127.0.0.1:{port}")]
    # Nobody listens there any more.
    assert health.main({"EOA_APP_BIND_PORT": str(port)}) == 1
    assert health.PORT == server.PORT


def test_no_proxy_of_the_environment_carries_a_request_off_the_stack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run's config holds the recipient (ADR 0012, Section 6): the clients of the agent host
    and of the services reach them directly, as the model's adapter reaches the model."""
    asked: list[str] = []

    class Peer(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args: object) -> None:
            return None

    class Proxy(Peer):
        def do_GET(self) -> None:
            asked.append(f"through the proxy: {self.path}")
            self.send_error(502)

    def serves(env: Mapping[str, str]) -> None:
        with ServiceClient(url) as service, AgentHostClient(url) as host:
            service.health()
            host.events("app-1")

    monkeypatch.setattr(server, "serve", serves)
    with HTTPServer(("127.0.0.1", 0), Peer) as peer, HTTPServer(("127.0.0.1", 0), Proxy) as proxy:
        url = f"http://127.0.0.1:{peer.server_address[1]}"
        for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.server_address[1]}")
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.setenv(name, "elsewhere.example")
        for each in (peer, proxy):
            threading.Thread(target=each.serve_forever, daemon=True).start()
        try:
            assert server.main([]) == 0
        finally:
            peer.shutdown()
            proxy.shutdown()
    assert asked == ["/health", "/runs/app-1/events"]


def run_module(*argv: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "eoa.app", *argv],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={"PYTHONPATH": str(SRC), "PATH": "", **env},
    )


def test_the_process_refuses_to_start_without_the_password_before_it_reaches_postgres() -> None:
    result = run_module(env={"EOA_PG_DSN": DSN, "EOA_AGENT_HOST_URL": "http://127.0.0.1:8003"})
    assert result.returncode != 0
    assert "PGPASSWORD" in result.stderr
    assert "Traceback" not in result.stderr


def test_the_process_refuses_to_start_with_an_empty_host_list() -> None:
    result = run_module(env={**ENV, "EOA_APP_HOSTS": ""})
    assert result.returncode != 0
    assert "EOA_APP_HOSTS" in result.stderr
    assert ENV["PGPASSWORD"] not in result.stderr


def test_the_process_takes_no_argument() -> None:
    result = run_module("health", env=ENV)
    assert result.returncode == 64
    assert "usage: python -m eoa.app" in result.stderr
