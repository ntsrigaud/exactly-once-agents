"""The checker's verdict on one run, from its run directory alone (plan Section 4.2, ADR 0005).

`judge(run_dir)` reads four files of the run directory (ADR 0005, Section 5) and needs no
judgement (plan Section 4.1, rule 5):

- `config.json` names the run, which must be the run of this directory (`run_id` is the
  directory's name), and the workload, whose expected multiset of effects is the workload's own
  (`eoa.workloads.w1.EXPECTED_EFFECTS` for W1), never a copy.
- `ledger.csv` holds the run's rows of both ledgers. Per tool, `duplicates` counts the rows
  beyond the expected count and `missing` the expected effects with no row; the verdict sums
  them over the tools. A row of a tool the workload does not expect is beyond its count of 0:
  it is a duplicate only, never a belief mismatch, since the state holds no effect id for it.
- `state.json` holds the agent's final state. `belief_mismatch` is true when `done` is true
  and, for some tool the workload expects, the effect ids the state holds differ from the
  `effect_id`s of the run's ledger rows of that tool. Each service numbers its own rows, so the
  ids are compared per tool.
- `events.jsonl` gives `restarts`, the number of `restart` events; `run_ms`, from `run_start`
  to `run_complete` or `run_failed`; and `recovery_ms`, from the first `crash` to that end,
  `None` without a crash.

A run whose end is `run_failed` gets a verdict like any other. A run directory that cannot be
judged raises `InputError` (a `ValueError`, `eoa.checker.files`) or `OSError`, naming the file
and what is wrong with it: the checker never guesses. That covers a missing, empty or damaged
file and every value the harness never writes:

- a `config.json` that is not a `RunConfig`, is the configuration of another run than its
  directory's, or names a workload the checker does not know;
- a `ledger.csv` without the frozen header, with a row of another run, with an `effect_id`
  that is not a positive decimal integer as the ledger writes it (`7`: no sign, no space, no
  leading zero), or with the same `effect_id` twice for one tool;
- a `state.json` whose `done` is not true or false, or whose effect id is not an integer of at
  least 1, the first id a service issues;
- an `events.jsonl` with a line that is not a JSON object, an event of another run, an `event`
  that is not one of the frozen names, a `ts` that is not an ISO 8601 timestamp with its UTC
  offset, no start or no end, an end before the start, or a crash after the end.

ADR 0008 records these definitions. This module imports no psycopg, so it loads on the native
tier.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

from eoa.checker.files import (
    InputError,
    decimal,
    parse_json,
    read_object,
    read_table,
    read_text,
)
from eoa.services.contract import EVENTS, LEDGER_COLUMNS, RunConfig, Verdict
from eoa.workloads import w1

END_EVENTS = ("run_complete", "run_failed")


@dataclass(frozen=True)
class Workload:
    """What the checker knows of a workload: its expected effects, and where its state holds them.

    `expected` maps a ledger tool name to the number of its effects in one run; `state_ids` maps
    a ledger tool name to the key of the final state that holds the effect id the tool returned.
    """

    expected: Mapping[str, int]
    state_ids: Mapping[str, str]


WORKLOADS: Mapping[str, Workload] = MappingProxyType(
    {
        "w1": Workload(
            expected=w1.EXPECTED_EFFECTS,
            state_ids=MappingProxyType(
                {w1.CHARGE_EFFECT: "charge_id", w1.EMAIL_EFFECT: "email_id"}
            ),
        )
    }
)

# The effect ids of the run's ledger rows, per ledger tool name.
Ledger = Mapping[str, Sequence[int]]


@dataclass(frozen=True)
class Belief:
    """What the final state claims: whether the run is done, and the effect ids it holds.

    `effect_ids` maps each ledger tool name the workload expects to the ids the state holds for
    it: one, or none when the state lacks the key.
    """

    done: bool
    effect_ids: Mapping[str, Sequence[int]]


@dataclass(frozen=True)
class Event:
    """One event of `events.jsonl`: its name, one of `contract.EVENTS`, and its time."""

    name: str
    at: datetime


def read_config(run_dir: Path) -> RunConfig:
    """The run's configuration, which must be that of the run `run_dir` is named after."""
    path = run_dir / "config.json"
    data = read_object(path, "the run's RunConfig")
    try:
        config = RunConfig.from_json(data)
    except (TypeError, ValueError, RecursionError) as error:
        # `RecursionError`: a value nested just under the depth the decoder reads parses, and
        # then its `repr`, in the message of the contract's error, recurses deeper than that.
        raise InputError(f"{path} is not a RunConfig: {error}") from error
    name = run_dir.resolve().name
    if config.run_id != name:
        raise InputError(
            f"{path} is the configuration of run {config.run_id!r}, not of the run its"
            f" directory {name!r} is named after"
        )
    return config


def read_ledger(run_dir: Path, run_id: str) -> dict[str, list[int]]:
    """The effect ids of `ledger.csv` per tool; every row must be a row of run `run_id`."""
    path = run_dir / "ledger.csv"
    header, rows = read_table(path)
    if header != LEDGER_COLUMNS:
        raise InputError(
            f"{path} has the header {list(header)}, not the ledger columns {list(LEDGER_COLUMNS)}"
        )
    ledger: dict[str, list[int]] = {}
    for line, row in rows:
        if row["run_id"] != run_id:
            raise InputError(
                f"{path} line {line} holds a row of run {row['run_id']!r}, not {run_id!r}"
            )
        effect_id = decimal(row["effect_id"], minimum=1)
        if effect_id is None:
            raise InputError(
                f"{path} line {line} holds the effect_id {row['effect_id']!r}, not a positive"
                " decimal integer as the ledger writes it"
            )
        effect_ids = ledger.setdefault(row["tool"], [])
        if effect_id in effect_ids:
            raise InputError(
                f"{path} line {line} holds the effect_id {effect_id} of {row['tool']} a second"
                " time; a service numbers each of its rows once"
            )
        effect_ids.append(effect_id)
    return ledger


def read_belief(run_dir: Path, workload: Workload) -> Belief:
    """What `state.json` claims about the tools `workload` expects."""
    path = run_dir / "state.json"
    state = read_object(path, "the agent's final state")
    done = state.get("done", False)
    if not isinstance(done, bool):
        raise InputError(f"{path}: done {done!r} must be true or false")
    effect_ids: dict[str, list[int]] = {}
    for tool, key in workload.state_ids.items():
        effect_ids[tool] = []
        if key in state:
            value = state[key]
            if isinstance(value, bool) or not isinstance(value, int):
                raise InputError(f"{path}: {key} {value!r} must be an integer effect id")
            if value < 1:
                raise InputError(
                    f"{path}: {key} {value} is not an effect id: a service numbers its rows from 1"
                )
            effect_ids[tool].append(value)
    return Belief(done=done, effect_ids=effect_ids)


def read_events(run_dir: Path, run_id: str) -> list[Event]:
    """The events of `events.jsonl`, in the file's order; each must be an event of `run_id`."""
    path = run_dir / "events.jsonl"
    events: list[Event] = []
    for number, text in enumerate(read_text(path).split("\n"), start=1):
        if not text.strip():
            continue
        where = f" line {number}"
        record = parse_json(path, text, where)
        if not isinstance(record, dict):
            raise InputError(f"{path}{where} holds {text.strip()[:40]!r}, not a JSON object")
        if record.get("run_id") != run_id:
            raise InputError(
                f"{path}{where} holds an event of run {record.get('run_id')!r}, not {run_id!r}"
            )
        name = record.get("event")
        if not isinstance(name, str) or name not in EVENTS:
            raise InputError(f"{path}{where} holds the event {name!r}, not one of {EVENTS}")
        events.append(Event(name=name, at=_timestamp(path, where, record.get("ts"))))
    return events


def _timestamp(path: Path, where: str, ts: object) -> datetime:
    """The time `ts` spells, which must carry its UTC offset: two such times can be compared."""
    try:
        at = datetime.fromisoformat(ts) if isinstance(ts, str) else None
    except ValueError:
        at = None
    if at is None or at.utcoffset() is None:
        raise InputError(
            f"{path}{where} holds the ts {ts!r}, not an ISO 8601 timestamp with its UTC offset"
        )
    return at


def effect_counts(expected: Mapping[str, int], ledger: Ledger) -> tuple[int, int]:
    """`(duplicates, missing)`: rows beyond, and effects short of, the expected count per tool."""
    duplicates = 0
    missing = 0
    for tool in sorted(set(expected) | set(ledger)):
        surplus = len(ledger.get(tool, ())) - expected.get(tool, 0)
        duplicates += max(surplus, 0)
        missing += max(-surplus, 0)
    return duplicates, missing


def belief_mismatch(belief: Belief, ledger: Ledger) -> bool:
    """Whether the state says done while, for some expected tool, its ids are not the ledger's.

    Only the tools the workload expects are compared: the state holds no effect id for any
    other tool, so a ledger row of an unexpected tool is a duplicate and never a mismatch.
    """
    if not belief.done:
        return False
    rows = {tool: sorted(ledger.get(tool, ())) for tool in belief.effect_ids}
    return any(list(ids) != rows[tool] for tool, ids in belief.effect_ids.items())


def _first(events: Sequence[Event], names: tuple[str, ...]) -> datetime | None:
    return next((event.at for event in events if event.name in names), None)


def _ms(start: datetime, end: datetime) -> float:
    return (end - start) / timedelta(milliseconds=1)


def timing(events: Sequence[Event], path: Path) -> tuple[int, float | None, float]:
    """`(restarts, recovery_ms, run_ms)` of a run's events, read from the file `path`."""
    start = _first(events, ("run_start",))
    if start is None:
        raise InputError(f"{path} has no run_start event")
    end = _first(events, END_EVENTS)
    if end is None:
        raise InputError(f"{path} has no {' or '.join(END_EVENTS)} event")
    if end < start:
        raise InputError(f"{path} ends the run at {end.isoformat()}, before its run_start")
    crash = _first(events, ("crash",))
    if crash is not None and crash > end:
        raise InputError(f"{path} holds a crash at {crash.isoformat()}, after the run's end")
    restarts = sum(1 for event in events if event.name == "restart")
    return restarts, None if crash is None else _ms(crash, end), _ms(start, end)


def judge(run_dir: Path) -> Verdict:
    """The verdict on the run whose directory is `run_dir`."""
    config = read_config(run_dir)
    workload = WORKLOADS.get(config.workload)
    if workload is None:
        raise InputError(
            f"{run_dir / 'config.json'} names the workload {config.workload!r}, which the"
            f" checker cannot judge; it knows {sorted(WORKLOADS)}"
        )
    ledger = read_ledger(run_dir, config.run_id)
    belief = read_belief(run_dir, workload)
    duplicates, missing = effect_counts(workload.expected, ledger)
    events = read_events(run_dir, config.run_id)
    restarts, recovery_ms, run_ms = timing(events, run_dir / "events.jsonl")
    return Verdict(
        duplicates=duplicates,
        missing=missing,
        belief_mismatch=belief_mismatch(belief, ledger),
        restarts=restarts,
        recovery_ms=recovery_ms,
        run_ms=run_ms,
    )


def write_verdict(run_dir: Path) -> Verdict:
    """Judge the run and write its `verdict.json`, the six fields in their order."""
    verdict = judge(run_dir)
    text = json.dumps(verdict.to_json(), indent=2) + "\n"
    (run_dir / "verdict.json").write_text(text, encoding="utf-8")
    return verdict
