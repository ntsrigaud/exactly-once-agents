"""Run a command beside both tool services: `python -m eoa.services.launch <command...>`.

The all-in-one launcher (`docker/allinone.sh`, ADR 0009) runs through it each role that needs the
whole stack, every role but `versions`, `check`, `unit` and `hello` (ticket #73), once
Postgres is up. It starts each service as a child process on 127.0.0.1, at its port in
`contract.SERVICE_PORTS` or at `EOA_<NAME>_PORT`, waits until each passes its health check
(bounded by `START_TIMEOUT_S`), runs the command with `EOA_<NAME>_URL` exported, then stops the
services and returns the command's exit status. A service that dies or never becomes healthy
fails the launch before the command runs; one that dies during the command fails it after.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence

import httpx

from eoa.services.contract import HEALTH_PATH, SERVICE_PORTS, SERVICES

START_TIMEOUT_S = 60.0
STOP_TIMEOUT_S = 10.0
POLL_S = 0.1

ServiceArgv = Callable[[str], list[str]]


def service_argv(name: str) -> list[str]:
    """The command of service `name`: the one the entrypoint's `service` role runs."""
    return [sys.executable, "-m", f"eoa.services.{name}"]


def _healthy(url: str) -> bool:
    try:
        reply = httpx.get(url + HEALTH_PATH, timeout=1.0)
    except httpx.HTTPError:
        return False
    return reply.status_code == 200


def _stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=STOP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def launch(command: Sequence[str], env: Mapping[str, str], argv: ServiceArgv = service_argv) -> int:
    """Run `command` beside both services; its exit status, or 1 when a service failed."""
    ports = {
        name: int(env.get(f"EOA_{name.upper()}_PORT") or SERVICE_PORTS[name]) for name in SERVICES
    }
    urls = {name: f"http://127.0.0.1:{port}" for name, port in ports.items()}
    processes: dict[str, subprocess.Popen[bytes]] = {}
    try:
        for name in SERVICES:
            processes[name] = subprocess.Popen(
                argv(name),
                env={**env, "EOA_SERVICE_HOST": "127.0.0.1", "EOA_SERVICE_PORT": str(ports[name])},
            )
        deadline = time.monotonic() + START_TIMEOUT_S
        for name, process in processes.items():
            while not _healthy(urls[name]):
                if process.poll() is not None:
                    print(
                        f"launch: service {name} exited with {process.returncode}"
                        " before it was healthy",
                        file=sys.stderr,
                    )
                    return 1
                if time.monotonic() >= deadline:
                    print(
                        f"launch: service {name} not healthy within {START_TIMEOUT_S} s",
                        file=sys.stderr,
                    )
                    return 1
                time.sleep(POLL_S)
        exported = {f"EOA_{name.upper()}_URL": url for name, url in urls.items()}
        status = subprocess.run(list(command), env={**env, **exported}, check=False).returncode
        died = [name for name, process in processes.items() if process.poll() is not None]
        if died:
            print(f"launch: service {', '.join(died)} exited during the command", file=sys.stderr)
            return status or 1
        return status
    finally:
        for process in processes.values():
            _stop(process)


def main(argv: Sequence[str]) -> int:
    command = list(argv[1:] if argv and argv[0] == "--" else argv)
    if not command:
        print("usage: python -m eoa.services.launch [--] <command> [args...]", file=sys.stderr)
        return 64
    return launch(command, os.environ)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
