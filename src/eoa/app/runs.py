"""The lookup: whether a run has ended, on the agent host's evidence (ADR 0012, Section 2).

A run is ended on evidence, never on a timer. For a run that is `started` or `interrupted`,
the application reads the run's events from the agent host (`GET /runs/<run_id>/events`,
`eoa.runtime.client.AgentHostClient.events`, with a bound of `LOOKUP_TIMEOUT_S`). The run is
ended when the reply is a 200 whose body holds a complete line with the event `run_complete`
or `run_failed`, the last one `supervise` writes for a run. The lookup then writes that status
and the event's `restarts` to the run's row. Any other outcome leaves the row as it is: a 404,
a 5xx, a broken connection, no answer within the bound, or events without their end.

The lookup runs outside any transaction that holds the run lock.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable

import httpx

from eoa.app.store import ENDED, Store

LOOKUP_TIMEOUT_S = 5.0

Events = Callable[[str], str]
"""`events(run_id)`: the run's `events.jsonl` as the agent host answered it with a 200; an
`httpx.HTTPError` for any other answer and for none."""

log = logging.getLogger("eoa.app")


def end_of(events: str) -> tuple[str, int | None] | None:
    """The status and the restarts of the end event in `events`; `None` when it holds none.

    Only a complete line counts, one that its newline ends: the agent host may be read while
    it writes the last one.
    """
    for line in events.split("\n")[:-1]:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("event") not in ENDED:
            continue
        restarts = record.get("restarts")
        counted = isinstance(restarts, int) and not isinstance(restarts, bool) and restarts >= 0
        return str(record["event"]), restarts if counted else None
    return None


def look_up(store: Store, events: Events, run_id: str) -> bool:
    """Look the run up once; `True` when this call wrote its end to the row."""
    try:
        text = events(run_id)
    except httpx.HTTPError as error:
        # Not evidence: the row stays as it is. The class is logged, never the message.
        log.info("lookup: run %s is not shown ended (%s)", run_id, type(error).__name__)
        return False
    return record_end(store, run_id, text)


def read_events(events: Events, run_id: str) -> str | None:
    """The run's events for its timeline (ADR 0013, Section 8); `None` when the agent host does
    not give them."""
    try:
        return events(run_id)
    except httpx.HTTPError as error:
        log.info("events: run %s has none to read (%s)", run_id, type(error).__name__)
        return None


def record_end(store: Store, run_id: str, text: str) -> bool:
    """Write the end that the run's events `text` show, if any; `True` when this call wrote it."""
    end = end_of(text)
    if end is None:
        return False
    status, restarts = end
    written = store.end_run(run_id, status, restarts)
    if written:
        log.info("lookup: run %s ended, %s", run_id, status)
    return written


def look_up_all(store: Store, events: Events, run_ids: Iterable[str]) -> None:
    """Look up each of `run_ids`: the runs that are not ended, as the store named them."""
    for run_id in run_ids:
        look_up(store, events, run_id)
