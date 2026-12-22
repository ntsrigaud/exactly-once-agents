"""The checker's verdict on one run, from its run directory alone (plan Section 4.2, ADR 0005).

`judge(run_dir)` reads four files of the run directory (ADR 0005, Section 5) and needs no
judgement (plan Section 4.1, rule 5):

- `config.json` names the workload, whose expected multiset of effects is the workload's own
  (`eoa.workloads.w1.EXPECTED_EFFECTS` for W1), never a copy.
- `ledger.csv` holds the run's rows of both ledgers. Per tool, `duplicates` counts the rows
  beyond the expected count and `missing` the expected effects with no row; the verdict sums
  them over the tools. A row of a tool the workload does not expect is beyond its count of 0.
- `state.json` holds the agent's final state. `belief_mismatch` is true when `done` is true
  and, for some tool, the effect ids the state holds differ from the `effect_id`s of the run's
  ledger rows of that tool. Each service numbers its own rows, so the ids are compared per tool.
- `events.jsonl` gives `restarts`, the number of `restart` events; `run_ms`, from `run_start`
  to `run_complete` or `run_failed`; and `recovery_ms`, from the first `crash` to that end,
  `None` without a crash.

A run whose end is `run_failed` gets a verdict like any other. A run directory that cannot be
judged (a missing file, a ledger row of another run, events without a start or an end) raises
`ValueError` or `OSError`, naming what is wrong: the checker never guesses. ADR 0008 records
these definitions. This module imports no psycopg, so it loads on the native tier.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

from eoa.services.contract import LEDGER_COLUMNS, RunConfig, Verdict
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


def read_config(run_dir: Path) -> RunConfig:
    path = run_dir / "config.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    try:
        return RunConfig.from_json(data)
    except TypeError as error:
        raise ValueError(f"{path} is not a RunConfig: {error}") from error


def read_ledger(run_dir: Path, run_id: str) -> dict[str, list[int]]:
    """The effect ids of `ledger.csv` per tool; every row must be a row of run `run_id`."""
    path = run_dir / "ledger.csv"
    ledger: dict[str, list[int]] = {}
    with path.open(encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source)
        if reader.fieldnames != list(LEDGER_COLUMNS):
            raise ValueError(
                f"{path} has the header {reader.fieldnames}, not the ledger columns"
                f" {list(LEDGER_COLUMNS)}"
            )
        for row in reader:
            if row["run_id"] != run_id:
                raise ValueError(f"{path} holds a row of run {row['run_id']!r}, not {run_id!r}")
            try:
                effect_id = int(row["effect_id"])
            except ValueError as error:
                raise ValueError(
                    f"{path} holds the effect_id {row['effect_id']!r}, not an integer"
                ) from error
            ledger.setdefault(row["tool"], []).append(effect_id)
    return ledger


def read_state(run_dir: Path) -> Mapping[str, Any]:
    path = run_dir / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError(f"{path} must hold one JSON object, the agent's final state")
    return state


def read_events(run_dir: Path) -> list[Mapping[str, Any]]:
    text = (run_dir / "events.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line]


def effect_counts(expected: Mapping[str, int], ledger: Ledger) -> tuple[int, int]:
    """`(duplicates, missing)`: rows beyond, and effects short of, the expected count per tool."""
    duplicates = 0
    missing = 0
    for tool in sorted(set(expected) | set(ledger)):
        surplus = len(ledger.get(tool, ())) - expected.get(tool, 0)
        duplicates += max(surplus, 0)
        missing += max(-surplus, 0)
    return duplicates, missing


def state_effect_ids(state: Mapping[str, Any], key: str) -> list[int]:
    """The effect ids the state holds under `key`: one, or none when the key is absent."""
    if key not in state:
        return []
    value = state[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"state.json: {key} {value!r} must be an integer effect id")
    return [value]


def belief_mismatch(workload: Workload, state: Mapping[str, Any], ledger: Ledger) -> bool:
    """Whether the state says done while, for some tool, its effect ids are not the ledger's."""
    believed = {tool: state_effect_ids(state, key) for tool, key in workload.state_ids.items()}
    if state.get("done") is not True:
        return False
    return any(ids != sorted(ledger.get(tool, ())) for tool, ids in believed.items())


def _first(events: Sequence[Mapping[str, Any]], names: tuple[str, ...]) -> datetime | None:
    for event in events:
        if event.get("event") in names:
            return datetime.fromisoformat(str(event.get("ts")))
    return None


def _ms(start: datetime, end: datetime) -> float:
    return (end - start) / timedelta(milliseconds=1)


def timing(events: Sequence[Mapping[str, Any]]) -> tuple[int, float | None, float]:
    """`(restarts, recovery_ms, run_ms)` of a run's events."""
    start = _first(events, ("run_start",))
    if start is None:
        raise ValueError("events.jsonl has no run_start event")
    end = _first(events, END_EVENTS)
    if end is None:
        raise ValueError(f"events.jsonl has no {' or '.join(END_EVENTS)} event")
    crash = _first(events, ("crash",))
    restarts = sum(1 for event in events if event.get("event") == "restart")
    return restarts, None if crash is None else _ms(crash, end), _ms(start, end)


def judge(run_dir: Path) -> Verdict:
    """The verdict on the run whose directory is `run_dir`."""
    config = read_config(run_dir)
    workload = WORKLOADS[config.workload]
    ledger = read_ledger(run_dir, config.run_id)
    state = read_state(run_dir)
    duplicates, missing = effect_counts(workload.expected, ledger)
    restarts, recovery_ms, run_ms = timing(read_events(run_dir))
    return Verdict(
        duplicates=duplicates,
        missing=missing,
        belief_mismatch=belief_mismatch(workload, state, ledger),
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
