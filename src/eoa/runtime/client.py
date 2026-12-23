"""The HTTP client of the agent host: what the harness sends a run to (ADR 0005, Section 4).

- `POST /runs` with a `RunConfig`: once every child is reaped, 200 with
  `{"run_id", "status", "restarts"}`; 409 for a `run_id` it ran already; 422 for an invalid one.
- `GET /runs/{run_id}/events`: 200 with the run's `events.jsonl`; 404 for a run it never ran.
- `GET /health`: 200 `{"service": "agent-host", "status": "ok", "services"}` when both tool
  services answer their health check from the agent host, 503 otherwise.

The agent host writes `events.jsonl` in its own run directory; the events endpoint lets a harness
that does not share its file system (the Compose runner) copy it into the run directory it keeps.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import TracebackType
from typing import Any, Self

import httpx

from eoa.services.contract import RunConfig

PORT = 8003
SERVICE = "agent-host"
HEALTH_PATH = "/health"
RUNS_PATH = "/runs"
EVENTS_PATH = "/runs/{run_id}/events"
# A run takes a few seconds; its workers are bounded by the supervisor, at most 4 of 60 s.
RUN_TIMEOUT_S = 300.0


def agent_host_url(env: Mapping[str, str]) -> str:
    """The agent host's base URL: `EOA_AGENT_HOST_URL`, else its Compose service address."""
    url = env.get("EOA_AGENT_HOST_URL")
    if url:
        return url
    if env.get("EOA_LAUNCHER") == "compose":
        return f"http://{SERVICE}:{PORT}"
    raise LookupError("EOA_AGENT_HOST_URL is unset and the launcher is not compose")


class AgentHostClient:
    """A client of the agent host at `base_url`, such as `agent_host_url(os.environ)`."""

    def __init__(self, base_url: str, timeout_s: float = RUN_TIMEOUT_S) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=timeout_s)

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
        self._http.close()

    def health(self) -> dict[str, Any]:
        reply = self._http.get(HEALTH_PATH)
        reply.raise_for_status()
        data: dict[str, Any] = reply.json()
        return data

    def run(self, config: RunConfig) -> dict[str, Any]:
        """Run `config` on the agent host; its reply once the run ended."""
        reply = self._http.post(RUNS_PATH, json=config.to_json())
        reply.raise_for_status()
        data: dict[str, Any] = reply.json()
        return data

    def events(self, run_id: str) -> str:
        """The run's `events.jsonl`, as the agent host wrote it."""
        reply = self._http.get(EVENTS_PATH.format(run_id=run_id))
        reply.raise_for_status()
        return reply.text
