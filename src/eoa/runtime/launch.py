"""Run a command beside the agent host: `python -m eoa.runtime.agent_host launch <command...>`.

The all-in-one launcher (`docker/allinone.sh`, ADR 0009) runs through it each role that needs the
whole stack, every role but `versions`, `check`, `unit` and `hello` (ticket #73), inside the
tool services' launcher (`eoa.services.launch`), so the agent host inherits their addresses. It
starts the agent host as a child process on 127.0.0.1, at `EOA_AGENT_HOST_PORT` or
`client.PORT`, waits until it passes its health check, which includes reaching both services
(bounded by `START_TIMEOUT_S`), runs the command with `EOA_AGENT_HOST_URL` exported, then stops
and reaps the agent host and returns the command's exit status. An agent host that dies or never
becomes healthy fails the launch before the command runs; one that dies during it fails it after.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence

import httpx

from eoa.runtime.client import HEALTH_PATH, PORT

START_TIMEOUT_S = 60.0
STOP_TIMEOUT_S = 10.0
POLL_S = 0.1


def agent_host_argv() -> list[str]:
    """The command of the agent host: the one the entrypoint's `agent-host` role runs."""
    return [sys.executable, "-m", "eoa.runtime.agent_host"]


def _healthy(url: str) -> bool:
    try:
        reply = httpx.get(url + HEALTH_PATH, timeout=5.0)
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


def launch(
    command: Sequence[str],
    env: Mapping[str, str],
    *,
    argv: Sequence[str] | None = None,
    port: int | None = None,
) -> int:
    """Run `command` beside the agent host; its exit status, or 1 when the agent host failed."""
    port = port if port is not None else int(env.get("EOA_AGENT_HOST_PORT") or PORT)
    url = f"http://127.0.0.1:{port}"
    host = subprocess.Popen(
        list(argv or agent_host_argv()),
        env={**env, "EOA_AGENT_HOST_HOST": "127.0.0.1", "EOA_AGENT_HOST_PORT": str(port)},
    )
    try:
        deadline = time.monotonic() + START_TIMEOUT_S
        while not _healthy(url):
            if host.poll() is not None:
                print(
                    f"launch: the agent host exited with {host.returncode} before it was healthy",
                    file=sys.stderr,
                )
                return 1
            if time.monotonic() >= deadline:
                print(
                    f"launch: the agent host not healthy within {START_TIMEOUT_S} s",
                    file=sys.stderr,
                )
                return 1
            time.sleep(POLL_S)
        status = subprocess.run(
            list(command), env={**env, "EOA_AGENT_HOST_URL": url}, check=False
        ).returncode
        if host.poll() is not None:
            print("launch: the agent host exited during the command", file=sys.stderr)
            return status or 1
        return status
    finally:
        _stop(host)


def main(argv: Sequence[str]) -> int:
    command = list(argv[1:] if argv and argv[0] == "--" else argv)
    if not command:
        print(
            "usage: python -m eoa.runtime.agent_host launch [--] <command> [args...]",
            file=sys.stderr,
        )
        return 64
    return launch(command, os.environ)
