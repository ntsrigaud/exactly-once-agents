"""The service processes and their all-in-one launcher (ticket 2.1, AC3).

`python -m eoa.services.<name>` is what the entrypoint's `service` role runs; `eoa.services.launch`
is how `docker/allinone.sh` starts both services beside Postgres, waits for their health checks,
runs the role, and stops them. The launcher runs here with stand-in services (a small HTTP
server answering `/health`), since the real ones need Postgres: `tests/integration/test_services.py`
checks the real ones under both launchers.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from eoa.services import contract, launch

SRC = Path(__file__).resolve().parents[3] / "src"

STAND_IN = """
import http.server, json, os
class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"status": "ok"}).encode()
        self.send_response(200 if self.path == "/health" else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
address = (os.environ["EOA_SERVICE_HOST"], int(os.environ["EOA_SERVICE_PORT"]))
http.server.HTTPServer(address, Health).serve_forever()
"""


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


def stand_in(name: str) -> list[str]:
    return [sys.executable, "-c", STAND_IN]


def refusing(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) != 0


@pytest.fixture
def env() -> dict[str, str]:
    ports = {name: free_port() for name in contract.SERVICES}
    return {
        **os.environ,
        "EOA_PAYMENTS_PORT": str(ports["payments"]),
        "EOA_EMAIL_PORT": str(ports["email"]),
    }


def python_m(module: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(SRC), "EOA_SERVICE_PORT": str(free_port())}
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("name", contract.SERVICES)
def test_the_service_module_refuses_an_unknown_command(name: str) -> None:
    result = python_m(f"eoa.services.{name}", "bogus")
    assert result.returncode == 64, result.stderr
    assert f"python -m eoa.services.{name}" in result.stderr


@pytest.mark.parametrize("name", contract.SERVICES)
def test_the_service_health_command_fails_without_a_service(name: str) -> None:
    result = python_m(f"eoa.services.{name}", "health")
    assert result.returncode == 1, result.stderr
    assert "unreachable" in result.stderr


def test_the_service_refuses_to_serve_without_a_dsn() -> None:
    env = {key: value for key, value in os.environ.items() if key != "EOA_PG_DSN"}
    result = subprocess.run(
        [sys.executable, "-m", "eoa.services.payments"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={**env, "PYTHONPATH": str(SRC)},
    )
    assert result.returncode != 0
    assert "EOA_PG_DSN" in result.stderr


def test_launch_runs_the_command_with_healthy_services_and_stops_them(
    env: dict[str, str], tmp_path: Path
) -> None:
    out = tmp_path / "urls"
    command = [
        sys.executable,
        "-c",
        "import os, sys; open(sys.argv[1], 'w').write("
        "os.environ['EOA_PAYMENTS_URL'] + ' ' + os.environ['EOA_EMAIL_URL'])",
        str(out),
    ]
    assert launch.launch(command, env, stand_in) == 0
    ports = {name: env[f"EOA_{name.upper()}_PORT"] for name in contract.SERVICES}
    assert out.read_text() == (
        f"http://127.0.0.1:{ports['payments']} http://127.0.0.1:{ports['email']}"
    )
    for port in ports.values():
        assert refusing(int(port)), f"a service still listens on {port}"


def test_launch_returns_the_command_status(env: dict[str, str]) -> None:
    command = [sys.executable, "-c", "raise SystemExit(3)"]
    assert launch.launch(command, env, stand_in) == 3


def test_launch_fails_without_running_the_command_when_a_service_dies(
    env: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = tmp_path / "ran"

    def broken(name: str) -> list[str]:
        if name == "email":
            return [sys.executable, "-c", "raise SystemExit(2)"]
        return stand_in(name)

    command = [sys.executable, "-c", f"open({str(marker)!r}, 'w')"]
    assert launch.launch(command, env, broken) == 1
    assert not marker.exists()
    assert "email" in capsys.readouterr().err
    assert refusing(int(env["EOA_PAYMENTS_PORT"]))


def test_launch_main_needs_a_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert launch.main([]) == 64
    assert "usage" in capsys.readouterr().err
