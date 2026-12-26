"""Sending a confirmed run to the agent host, once (ADR 0012, Section 2, steps 3 and 4).

`Starter` is called after the transaction that wrote the run's row was committed. It starts a
thread that sets the run's variants on both tool services, as the harness does, sends the run,
and waits for its answer, up to `RUN_TIMEOUT_S`. No run is ever sent twice, whatever happens:
a request whose answer was lost may have started the run.

What the row says afterwards:

- the agent host answered 200 with the run's end: that end;
- the run was certainly not run (its variants could not be set, the connection was never made,
  no thread could start, or the agent host answered 422, which it does before any worker):
  `run_failed`;
- anything else, the end of the wait included: `interrupted`, which is not an end. The lookup
  (`eoa.app.runs`) ends it, on the agent host's events alone.

The log names the run and the class of an error, never its message, which can hold a value.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

import httpx

from eoa.app.store import ENDED, Store
from eoa.services.contract import RunConfig

log = logging.getLogger("eoa.app")

NOT_CONNECTED = (httpx.ConnectError, httpx.ConnectTimeout)
INVALID_RUN = 422


def _end(reply: object, run_id: str) -> tuple[str, int | None] | None:
    """The end the agent host's 200 states for the run, or `None` when it states none."""
    if not isinstance(reply, dict) or reply.get("run_id") != run_id:
        return None
    status, restarts = reply.get("status"), reply.get("restarts")
    if status not in ENDED:
        return None
    counted = type(restarts) is int and restarts >= 0
    return status, restarts if counted else None


class Starter:
    """Starts runs on the agent host and writes how each ended to `store`.

    `set_variants(config)` sets the run's variants on both services, and `send(config)` sends
    the run and returns the agent host's answer once the run ended.
    """

    def __init__(
        self,
        store: Store,
        set_variants: Callable[[RunConfig], None],
        send: Callable[[RunConfig], Any],
    ) -> None:
        self.store = store
        self.set_variants = set_variants
        self.send = send

    def __call__(self, config: RunConfig) -> None:
        """Start `config` in a thread of its own; return at once."""
        # A daemon: a process that stops does not wait for a run. The next start marks the run
        # `interrupted`, and the lookup reads its end.
        thread = threading.Thread(
            target=self.perform, args=(config,), name=config.run_id, daemon=True
        )
        try:
            thread.start()
        except RuntimeError as error:
            self._write(config.run_id, ("run_failed", None), f"not sent, {type(error).__name__}")

    def perform(self, config: RunConfig) -> None:
        """Send the run, wait for its answer, and write its row."""
        end, why = self._send(config)
        self._write(config.run_id, end, why)

    def _send(self, config: RunConfig) -> tuple[tuple[str, int | None] | None, str]:
        """The run's end, or `None` when nothing shows one, with the reason for the log."""
        try:
            self.set_variants(config)
        except Exception as error:
            return ("run_failed", None), f"not sent, variants: {type(error).__name__}"
        try:
            reply = self.send(config)
        except NOT_CONNECTED as error:
            return ("run_failed", None), f"not sent, {type(error).__name__}"
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status == INVALID_RUN:
                return ("run_failed", None), "refused by the agent host, 422"
            return None, f"answered {status}"
        except Exception as error:
            return None, type(error).__name__
        return _end(reply, config.run_id), "answered 200"

    def _write(self, run_id: str, end: tuple[str, int | None] | None, why: str) -> None:
        # Neither write changes a run that is ended: the lookup may have written its end first.
        try:
            if end is None:
                self.store.interrupt(run_id)
            else:
                self.store.end_run(run_id, *end)
        except Exception as error:
            # The row stays `started`: the lookup reads its end, as for a run `interrupted`.
            log.error("run %s: its row was not written (%s)", run_id, type(error).__name__)
            return
        log.info("run %s: %s (%s)", run_id, "interrupted" if end is None else end[0], why)
