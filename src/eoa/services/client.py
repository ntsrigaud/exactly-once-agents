"""The HTTP client of a tool service (ADR 0005): what the runtime binds W1's tools to.

`call` raises the `httpx` error of a failed call unchanged: an HTTP error status raises
`httpx.HTTPStatusError`; the `lost_reply` fault, a reset connection after the commit, raises a
connection error (`httpx.ReadError` or `httpx.RemoteProtocolError`), never a timeout. A
connection error is the one failure W1's retry policy (`w1.TOOL_RETRY`) retries. A client
timeout (`httpx.TimeoutException`, after `TIMEOUT_S`) is not one and is not retried: it fails
the node at once, as an HTTP error status does.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import TracebackType
from typing import Any, Self

import httpx

from eoa.services.contract import (
    EFFECTS_PATH,
    HEALTH_PATH,
    IDEMPOTENCY_HEADER,
    VARIANTS_PATH,
    Variants,
)
from eoa.services.ledger import Effect

TIMEOUT_S = 10.0


class ServiceClient:
    """A client of the service at `base_url`, such as `contract.service_url("payments", env)`."""

    def __init__(self, base_url: str, timeout_s: float = TIMEOUT_S) -> None:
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

    def call(self, run_id: str, args: Mapping[str, Any], key: str | None = None) -> Effect:
        """Perform the tool call; return the committed ledger row the service replied with."""
        headers = {IDEMPOTENCY_HEADER: key} if key is not None else {}
        reply = self._http.post(
            EFFECTS_PATH, json={"run_id": run_id, "args": dict(args)}, headers=headers
        )
        reply.raise_for_status()
        return Effect.from_json(reply.json())

    def set_variants(self, run_id: str, variants: Variants) -> Variants:
        reply = self._http.put(VARIANTS_PATH.format(run_id=run_id), json=variants.to_json())
        reply.raise_for_status()
        return Variants.from_json(reply.json())

    def read_back(self, run_id: str, key: str) -> list[Effect]:
        reply = self._http.get(EFFECTS_PATH, params={"run_id": run_id, "key": key})
        reply.raise_for_status()
        return [Effect.from_json(effect) for effect in reply.json()["effects"]]

    def health(self) -> dict[str, Any]:
        reply = self._http.get(HEALTH_PATH)
        reply.raise_for_status()
        data: dict[str, Any] = reply.json()
        return data
