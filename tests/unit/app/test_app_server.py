"""The process of the web application (ticket 5.3, #167, AC6 and AC7; ADR 0012, Sections 1, 6
and 7): what it reads from its environment, and what it refuses to start without.
"""

from __future__ import annotations

import subprocess
import sys
import threading
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from eoa.app import health, postgres, server
from eoa.app.starts import Starter
from eoa.app.store import MemoryStore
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
    app = server.application(server.settings(ENV))
    assert done == [DSN, "ensure", "interrupt_started"]
    held = app.state.eoa
    assert isinstance(held.model, LiveChatModel)
    assert held.model.base_url == ENV["EOA_LLM_URL"]
    assert isinstance(held.start, Starter)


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
    def fails(found: server.Settings) -> None:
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
