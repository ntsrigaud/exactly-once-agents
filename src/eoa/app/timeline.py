"""The story of an order, told from what was recorded of its run (ADR 0013, Section 8).

`tell` is a function of records alone: the run's row, its ledger entries, when the intent of its
charge was committed, and the text of its events, or `None` when the agent host gave none. Each
step names its source, and no step is invented: one whose source is missing is left out and a
note says so (Table 10).

Three steps are concluded from the records and not read in one: `reply_lost`, `result_known` and
`payment_found`. They are told only of a run that has ended, and they have no time.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from eoa.app.store import ENDED, Entry, Run
from eoa.services.contract import EVENTS

# The sentence of each step (ADR 0013, Table 9), in the table's order, which is also the order of
# steps that have one time. `stopped` is the sentence of a `crashed` that no user chose.
TEXTS = {
    "started": "The order was confirmed and its run was recorded.",
    "charged": "The card was charged.",
    "reply_lost": (
        "The payment service's answer was lost, as chosen for this order, so the agent did not"
        " know that it had paid."
    ),
    "crashed": "The agent crashed just after the payment.",
    "stopped": "The agent stopped unexpectedly.",
    "restarted": "The agent was started again.",
    "result_known": (
        "The agent found the result of the payment in its own record and did not pay again."
    ),
    "payment_found": (
        "The agent asked the payment service, found the earlier payment and did not pay again."
    ),
    "charged_again": "The card was charged again for the same order.",
    "receipt_sent": "The receipt was sent.",
    "completed": "The order was completed.",
    "failed": "The agent gave up on the order.",
}
RANK = {step: rank for rank, step in enumerate(TEXTS)}

# What is said when a record is missing, in the order of ADR 0013, Table 10. Each sentence is true
# in every state its note is given in: a run that is not ended may be dead or may never have
# started, and the row may count the restarts that the events do not show.
NOTES = {
    "run_not_ended": (
        "The end of this order is not known yet. These are the steps known so far, without those"
        " that can only be concluded after the end."
    ),
    "events_unavailable": (
        "The agent's own record of its work could not be read. The charges and receipts are those"
        " of the services. If the agent stopped or was started again, the steps do not show it."
    ),
    "events_incomplete": (
        "A part of the agent's own record of its work is missing, could not be read or does not"
        " fit how the order ended. If that part tells of a crash or a restart, the steps do not"
        " show it."
    ),
    "intent_unavailable": (
        "No record says that the agent had the result of the payment, so why it did or did not pay"
        " again is not known."
    ),
    "failure_not_seen": (
        "No record shows that the failure chosen for this order happened, so it may not have"
        " happened."
    ),
}


@dataclass(frozen=True)
class Step:
    """One thing that happened, the record that says so, and when, if a record gives a time."""

    step: str
    source: str
    at: datetime | None
    text: str


@dataclass(frozen=True)
class Note:
    code: str
    text: str


@dataclass(frozen=True)
class Timeline:
    steps: tuple[Step, ...]
    notes: tuple[Note, ...]


@dataclass(frozen=True)
class _Event:
    name: str
    at: datetime
    chosen: bool
    """A crash at the point a user can choose, `T4`: just after the payment."""
    at_charge: bool
    """An event that names the step of the agent that pays."""


def _event(line: str, run_id: str) -> _Event | None:
    """The event of a line of the run's `events.jsonl`; `None` when it cannot be read as one."""
    try:
        record = json.loads(line)
        if not isinstance(record, dict) or record.get("run_id") != run_id:
            return None
        name, ts = record.get("event"), record.get("ts")
        if name not in EVENTS or not isinstance(ts, str):
            return None
        at = datetime.fromisoformat(ts)
        if at.tzinfo is None:
            return None
        at = at.astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    return _Event(str(name), at, record.get("point") == "T4", record.get("node") == "charge")


def _read(text: str, run_id: str) -> tuple[list[_Event], bool]:
    """The events that can be read, in the order of their times, and whether all could be."""
    *lines, rest = text.split("\n")
    read = [_event(line, run_id) for line in lines]
    events = [event for event in read if event is not None]
    whole = rest == "" and len(events) == len(read)
    return sorted(events, key=lambda event: (event.at, EVENTS.index(event.name))), whole


def _step(step: str, source: str, at: datetime | None = None, *, text: str | None = None) -> Step:
    return Step(step, source, at, TEXTS[text or step])


def _known_from(events: Sequence[_Event], known_at: datetime | None) -> int | None:
    """Where in `events` the agent was started again after a crash that the committed intent of
    the charge came before; `None` when it was not."""
    for index, event in enumerate(events):
        paid = event.name == "crash" and event.chosen and event.at_charge
        if paid and known_at is not None and known_at < event.at:
            for later, following in enumerate(events[index:], index):
                if following.name == "restart":
                    return later
    return None


def tell(
    run: Run, ledger: Sequence[Entry], known_at: datetime | None, events: str | None
) -> Timeline:
    """The steps of `run` in their order, and a note for each thing that is not known.

    `ledger` is the run's entries on both services, `known_at` when the intent of its charge was
    committed, or `None` when it is not there or is not committed, and `events` the text of its
    `events.jsonl`, or `None` when the agent host did not give it.
    """
    ended = run.status in ENDED
    read, whole = ([], True) if events is None else _read(events, run.run_id)
    by_time = sorted(ledger, key=lambda entry: entry.committed_at)
    charges = [entry.committed_at for entry in by_time if entry.service == "payments"]
    receipts = [entry.committed_at for entry in by_time if entry.service == "email"]
    crashes = [event for event in read if event.name == "crash"]
    end = next((event for event in read if ended and event.name == run.status), None)
    if events is not None and ended and end is None:
        # The agent host always writes the end: a file without it is one that is not whole.
        whole = False

    # A step without a time is put right after the one it follows, once the others are in order.
    timed: list[tuple[datetime, Step, list[Step]]] = [
        (run.started_at, _step("started", "run", run.started_at), [])
    ]
    for index, at in enumerate(charges):
        after: list[Step] = []
        if index == 0 and ended and run.fault == "T3" and (run.fix != "none" or len(charges) > 1):
            after.append(_step("reply_lost", "choice"))
            read_back = len(charges) == 1 and known_at is not None
            if read_back and events is not None and whole and not crashes:
                after.append(_step("payment_found", "choice"))
        timed.append((at, _step("charged_again" if index else "charged", "ledger", at), after))
    known_from = None
    if ended and len(charges) == 1 and receipts:
        known_from = _known_from(read, known_at)
    for index, event in enumerate(read):
        if event.name == "crash":
            text = "crashed" if event.chosen else "stopped"
            timed.append((event.at, _step("crashed", "events", event.at, text=text), []))
        elif event.name == "restart":
            after = [_step("result_known", "intent")] if index == known_from else []
            timed.append((event.at, _step("restarted", "events", event.at), after))
    timed += [(at, _step("receipt_sent", "ledger", at), []) for at in receipts]
    if ended:
        last = "completed" if run.status == "run_complete" else "failed"
        source, at_end = ("run", run.ended_at) if end is None else ("events", end.at)
        # The table holds a time for every ended run; without one the end would still be last.
        timed.append((at_end or datetime.max.replace(tzinfo=UTC), _step(last, source, at_end), []))
    timed.sort(key=lambda each: (each[0], RANK[each[1].step]))
    steps = [step for _, timed_step, after in timed for step in (timed_step, *after)]

    chosen_crash = any(event.chosen for event in crashes)
    unseen = (run.fault == "T4" and whole and not chosen_crash) or (
        run.fault == "T3" and run.fix == "none" and len(charges) == 1
    )
    given = {
        "run_not_ended": not ended,
        "events_unavailable": events is None,
        "events_incomplete": not whole,
        "intent_unavailable": ended and run.fix != "none" and bool(charges) and known_at is None,
        "failure_not_seen": ended and events is not None and unseen,
    }
    notes = tuple(Note(code, text) for code, text in NOTES.items() if given[code])
    return Timeline(tuple(steps), notes)
