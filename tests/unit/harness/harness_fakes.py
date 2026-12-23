"""A stack that runs no process, for the harness's unit tests.

`FakeStack` stands in for the running stack (`eoa.harness.run.Stack`): both tool services, the
agent host and Postgres. A run on it behaves as W1 does on the real one, as far as the run
directory shows: one charge and one email, a second charge after a crash at T4, the events of
the supervisor, and a final state that holds the last effect ids. It records every call, so a
test can read the order of the run protocol's steps (ADR 0005, Section 4).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from eoa.harness import StackError
from eoa.services.contract import TOOLS, RunConfig, Variants
from eoa.services.ledger import Effect

T0 = datetime(2026, 12, 23, 9, 0, 0, tzinfo=UTC)
GIT_SHA = "2b36cbc0aa11bb22cc33dd44ee55ff6677889900"
# As `docker image inspect --format '{{.Id}}'` prints the id of an image.
IMAGE_ID = "sha256:" + "8da10a247c54" + "0" * 52
IMAGE_VERSIONS = {"python": "3.12.16", "debian_packages": {"libpq5": "19.0-2.pgdg13+1"}}


class FakeStack:
    """A stack whose runs charge once, or twice after a crash at T4, and email once."""

    def __init__(
        self,
        status: str = "run_complete",
        fail_at: str | None = None,
        duplicated: str = "payments",
    ) -> None:
        self.status = status
        self.fail_at = fail_at
        # The service whose effect a run that crashes at T4 shows twice: `payments`, as W1
        # does, or `email`, a wrong result with the same number of duplicates.
        self.duplicated = duplicated
        self.calls: list[tuple[Any, ...]] = []
        self.variants: dict[tuple[str, str], Variants] = {}
        self.ran: list[RunConfig] = []
        self.closed = False
        self._ledger: dict[str, list[Effect]] = {}
        self._events: dict[str, str] = {}
        self._state: dict[str, dict[str, Any]] = {}
        self._next_id = {"payments": 0, "email": 0}

    def _step(self, name: str, *detail: Any) -> None:
        self.calls.append((name, *detail))
        if self.fail_at == name:
            raise StackError(f"{name} failed: the stack is down")

    def _effect(self, service: str, run_id: str, at: float) -> Effect:
        self._next_id[service] += 1
        return Effect(
            effect_id=self._next_id[service],
            tool=TOOLS[service],
            args_hash="0" * 64,
            idempotency_key=None,
            run_id=run_id,
            committed_at=T0 + timedelta(milliseconds=at),
        )

    def set_variants(self, service: str, run_id: str, variants: Variants) -> None:
        self._step("set_variants", service, run_id)
        self.variants[(service, run_id)] = variants

    def run(self, config: RunConfig) -> Mapping[str, Any]:
        self._step("run", config.run_id)
        self.ran.append(config)
        run_id = config.run_id
        crashed = config.fault == "T4"
        charges = [self._effect("payments", run_id, 100)]
        events: list[tuple[float, str]] = [(0, "run_start"), (5, "worker_start")]
        emails: list[Effect] = []
        if crashed:
            if self.duplicated == "payments":
                charges.append(self._effect("payments", run_id, 400))
            else:
                emails.append(self._effect("email", run_id, 450))
            events += [(200, "crash"), (210, "restart"), (215, "worker_start")]
        email = self._effect("email", run_id, 500)
        emails.append(email)
        events.append((900, self.status))
        self._ledger[run_id] = [*charges, *emails]
        self._events[run_id] = "".join(
            json.dumps(
                {
                    "ts": (T0 + timedelta(milliseconds=at)).isoformat(),
                    "run_id": run_id,
                    "event": event,
                }
            )
            + "\n"
            for at, event in events
        )
        self._state[run_id] = {
            "run_id": run_id,
            "amount_cents": 1250,
            "email": "customer@example.test",
            "messages": [object()],
            "charge_id": charges[-1].effect_id,
            "email_id": email.effect_id,
            "done": True,
        }
        return {"run_id": run_id, "status": self.status, "restarts": int(crashed)}

    def events(self, run_id: str) -> str:
        self._step("events", run_id)
        return self._events[run_id]

    def ledger(self, run_id: str) -> Sequence[Effect]:
        self._step("ledger", run_id)
        return self._ledger[run_id]

    def state(self, run_id: str) -> Mapping[str, Any]:
        self._step("state", run_id)
        return self._state[run_id]

    def close(self) -> None:
        self.closed = True
